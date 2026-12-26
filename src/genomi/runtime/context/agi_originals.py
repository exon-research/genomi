"""Place explicitly selected, content-verified inputs in private storage."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re

from ...active_genome_index._agi_readiness import active_genome_index_readiness
from ...active_genome_index.alignment import paired_fastq_r2_name
from ...active_genome_index.identity import source_content_sha256
from ...active_genome_index.source_intake.originals import hold_originals
from ...active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from ..paths import expand_user_path, genomi_data_root
from ..private_storage import ensure_private_directory, read_private_json
from .agi_access import active_accessible_agi_record
from .agi_registry import require_registered_agi_revision
from .original_moves import ORIGINALS, MoveError, relocate, signature
from .storage import context_authority_lock, load_registry


def _manifest(run, home):
    path = Path(run["agi_intake_source_path"])
    if (not re.fullmatch(r"multi-sha256-[a-f0-9]{64}", run["agi_id"])
            or path != home / run["agi_id"] / "members.json"):
        raise MoveError("invalid_manifest")
    doc = read_private_json(path)
    if (sorted(doc["digests"] + doc.get("inherited_digests", [])) != run["agi_member_digests"]
            or doc["source"].get("base_agi_snapshot_id") != run.get("agi_parent_snapshot_id")
            or len(doc["digests"]) != len(doc["source"]["members"])):
        raise MoveError("manifest_changed")
    return doc


def _entries(doc):
    return zip(doc["source"]["members"], doc["digests"], strict=True)


def _single_digest(run):
    # For read inputs the snapshot can identify a derived callset. The
    # content-addressed project key identifies the original container.
    match = re.fullmatch(r".+-sha256-([a-f0-9]{64})", run["agi_id"])
    return match[1] if match else run.get("source_content_sha256")


def original_digests(run):
    """Resolve content identities without reading original paths or manifests."""
    digests = run.get("agi_member_digests")
    if digests:
        return list(digests)
    if run.get("agi_source_format") == "multi":
        return []
    single = _single_digest(run)
    return [d for d in (single, run.get("agi_mate_digest")) if d]


def _inputs(run, home):
    path = Path(run["agi_intake_source_path"])
    if run["agi_source_format"] != "multi":
        inputs = {path: _single_digest(run)}
        if run["agi_source_format"] == "fastq" and not run.get("agi_source_member"):
            name = paired_fastq_r2_name(path.name)
            if not name or not run.get("agi_mate_digest"):
                raise MoveError("unverified_read_pair")
            inputs[path.with_name(name)] = run["agi_mate_digest"]
        return inputs, [set(inputs)]
    inputs, pairs = {}, {}
    for member, digest in _entries(_manifest(run, home)):
        item = Path(member["path"])
        inputs[item] = digest
        if member["role"].startswith("reads_"):
            pairs.setdefault(member.get("pair"), set()).add(item)
    return inputs, list(pairs.values())


def registered_originals(run):
    """Resolve only the selected delivery and its explicitly approved ancestors."""
    from .agi_access import agi_access_approved

    home = genomi_data_root().resolve()
    with context_authority_lock():
        needed = sorted(original_digests(run))
        paths, seen = {}, set()
        while run and run.get("agi_intake_source_path"):
            snapshot = run["agi_snapshot_id"]
            if snapshot in seen:
                raise ValueError("invalid_source_lineage")
            seen.add(snapshot)
            current, _ = _inputs(run, home)
            paths.update(current)
            if sorted(paths.values()) == needed:
                return paths
            parent = run.get("agi_parent_snapshot_id")
            if not parent:
                break
            registry = load_registry()
            agi_id = registry["agi_revisions"].get(parent, {}).get("agi_id")
            if not agi_id or not agi_access_approved(agi_id):
                raise ValueError("approved_parent_snapshot_required")
            run = registry["agis"].get(agi_id)
            if not run or run.get("agi_snapshot_id") != parent:
                break
            require_registered_agi_revision(run)
    raise ValueError("original_inventory_unavailable")


def placement_status(run):
    """Cheap path inventory only. Presence alone cannot certify recoverability."""
    count = len(original_digests(run))
    state = {"role": "ingestion_source_for_digitization", "hidden_after_digitization": True,
             "original_count": count, "available_count": 0}
    if not run.get("agi_intake_source_path"):
        return {**state, "availability": "no_local_paths"}
    try:
        inputs, _ = _inputs(run, genomi_data_root().resolve())
        if run.get("agi_parent_snapshot_id") and len(inputs) < count:
            # An appended manifest describes only the newly supplied files.
            # Include parent paths only when the same session approved them.
            try:
                inputs = registered_originals(run)
            except (OSError, ValueError, TypeError, KeyError, MoveError):
                pass
        available = sum(p.is_file() or (p.suffix == ".genome" and p.is_dir()) for p in inputs)
    except (OSError, ValueError, TypeError, KeyError, MoveError):
        return {**state, "availability": "inventory_unavailable"}
    state.update(available_count=available, registered_path_count=len(inputs))
    if available == len(inputs) == count:
        state["availability"] = "present_unverified"
    elif available:
        state["availability"] = "partial"
    else:
        state["availability"] = "offline" if len(inputs) == count else "inventory_unavailable"
    return state


def _selected(snapshot, home):
    run = active_accessible_agi_record()
    if not run or not snapshot or run.get("agi_snapshot_id") != snapshot:
        raise MoveError("approved_active_snapshot_required")
    revision = require_registered_agi_revision(run)
    state = active_genome_index_readiness(run["agi_path"])
    if (not state.get("complete") or state.get("agi_record_limit") is not None
            or state.get("agi_snapshot_id") != snapshot):
        raise MoveError("complete_snapshot_required")
    agi_path = Path(revision["agi_path"])
    return (*_inputs(run, home), agi_path, revision["agi_artifact_sha256"], signature(agi_path))


def _updates(registry, replacements, home, agi_reader):
    manifests = {}
    moved = {digest for digest, _ in replacements.values()}
    for run in registry["agis"].values():
        name = run.get("agi_intake_source_path")
        if not name:
            continue
        if run.get("agi_source_format") != "multi":
            if run.get("agi_mate_digest") and run.get("agi_source_format") == "fastq":
                pair, _ = _inputs(run, home)
                matched = {p for p, digest in pair.items() if p in replacements and replacements[p][0] == digest}
                if matched and matched != set(pair):
                    raise MoveError("read_pair_required")
            if Path(name) in replacements:
                digest, destination = replacements[Path(name)]
                if _single_digest(run) == digest:
                    run["agi_intake_source_path"] = str(destination)
            continue
        if not moved.intersection(run.get("agi_member_digests", [])):
            continue
        doc = _manifest(run, home)
        if run["agi_snapshot_id"] == agi_reader.verified_snapshot_id:
            # Recheck the exact document we will publish, while holding the
            # authority lock. Do not open other profiles' indexes for a move.
            from ...active_genome_index.source_intake.multi_plan import verify_registered_manifest
            try:
                verify_registered_manifest(doc, run["agi_id"], agi_reader.agi_member_sources())
            except (KeyError, ValueError, TypeError):
                raise MoveError("manifest_changed") from None
        for member, digest in _entries(doc):
            replacement = replacements.get(Path(member["path"]))
            if replacement and digest == replacement[0]:
                member["path"] = str(replacement[1])
                manifests[name] = doc
    return manifests


def _original(value, home):
    raw = expand_user_path(value)
    if raw.is_symlink():
        raise MoveError("symlink_original")
    path = raw.resolve(strict=True)
    if path.is_relative_to(home) or home.is_relative_to(path):
        raise MoveError("protected_location")
    return path


def _preflight(path, digest, home):
    if path.is_symlink():
        raise MoveError("symlink_original")
    if path.is_dir():
        if path.suffix.lower() != ".genome" or any(
            p.is_symlink() or not (p.is_file() or p.is_dir()) for p in path.rglob("*")
        ):
            raise MoveError("unsafe_bundle")
    elif not path.is_file():
        raise MoveError("invalid_original")
    identity = signature(path)
    # Preserve sibling names for paired reads, without exposing a user's
    # original directory structure inside the library.
    folder = hashlib.sha256(os.fsencode(path.parent)).hexdigest()[:24]
    parent = ensure_private_directory(home / ORIGINALS / folder, private_root=home)
    destination = parent / path.name
    if identity[0] != parent.stat().st_dev:
        raise MoveError("cross_device_move")
    if os.path.lexists(destination):
        raise MoveError("destination_occupied")
    if source_content_sha256(path) != digest or signature(path) != identity:
        raise MoveError("original_changed")
    return {"src": str(path), "dst": str(destination), "identity": identity}


def move_originals(snapshot: str, sources: list[str]) -> dict:
    home = genomi_data_root().resolve()
    with context_authority_lock():
        selected = _selected(snapshot, home)
    inputs, pairs, agi_path, artifact_digest, _ = selected
    paths = {_original(value, home) for value in sources}
    if not paths or len(paths) != len(sources) or not paths.issubset(inputs):
        raise MoveError("registered_originals_required")
    if any(paths & pair and not pair <= paths for pair in pairs):
        raise MoveError("read_pair_required")
    # Hash large inputs without holding the registry lock. Recheck the
    # selected revision, consent, membership and file identities at commit.
    agi_reader = open_reader(agi_path, need=ActiveGenomeIndexNeed.REFERENCE,
                             expected_artifact_sha256=artifact_digest, expected_snapshot_id=snapshot)
    moves = [_preflight(path, inputs[path], home) for path in sorted(paths)]
    replacements = {Path(m["src"]): (inputs[Path(m["src"])], m["dst"]) for m in moves}
    with hold_originals(paths), context_authority_lock():
        if _selected(snapshot, home) != selected:
            raise MoveError("selection_changed")
        registry = load_registry()
        manifests = _updates(registry, replacements, home, agi_reader)
        relocate(moves, manifests, registry)
    return {"status": "completed", "agi_snapshot_id": snapshot,
            "moved_count": len(moves), "originals_location": "genomi_library"}


def placement_action(snapshot: str) -> dict | None:
    home = genomi_data_root().resolve()
    run = active_accessible_agi_record()
    if not run or run.get("agi_snapshot_id") != snapshot:
        return None
    try:
        inputs, _ = _inputs(run, home)
    except (ValueError, OSError, TypeError, KeyError):
        return None
    available = sum(not path.is_relative_to(home) for path in inputs)
    if not available:
        return None
    return {
        "action": "ask_user",
        "question": "Keep the originals in place or move selected originals to Genomi on the same disk?",
        "choices": ["keep_in_place", "move_to_library"],
        "original_count": available,
        "operation": "active_genome_index.move_originals",
        "params": {"agi_snapshot_id": snapshot},
        "missing_inputs": ["sources", "confirmed_by_user"],
    }
