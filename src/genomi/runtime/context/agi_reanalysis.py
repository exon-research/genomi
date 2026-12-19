"""Explicit, non-destructive reanalysis of a verified local input archive."""

from __future__ import annotations

from pathlib import Path
import tempfile

from ...active_genome_index import archive
from ...active_genome_index.source_intake.multi_alignment import AlignmentDependencyError
from ...active_genome_index.source_intake.reanalysis import rebuild
from ..paths import expand_user_path, genomi_data_root
from .agi_detached import DetachedSnapshot, register_detached
from .agi_originals import original_digests
from .agi_preservation import _selected, require_archive, selected_reader
from .agi_selection import _existing_owner
from .normalize import _attach_agi_to_user, _find_user, _grant_agi_access
from .storage import (
    context_authority_lock, discard_unpublished_project, load_context, load_registry, save_context_and_registry,
)


def _owner(registry, run):
    nickname = _existing_owner(registry, run, None)
    if not nickname:
        raise ValueError("explicit_genome_owner_required")
    owner = _find_user(registry, nickname)
    if not owner or run["agi_id"] not in owner["agi_ids"]:
        raise ValueError("member_owner_mismatch")
    return owner


def reanalyze(snapshot, reference):
    parent, reader = selected_reader(snapshot)
    home = genomi_data_root()
    owner = _owner(load_registry(), parent)
    reference = expand_user_path(reference).resolve(strict=True) if reference else None
    with archive.ensure_lease(), tempfile.TemporaryDirectory(dir=home) as stage:
        manifest, _ = require_archive(parent)
        members = reader.agi_member_sources()
        if (not reference and (parent["agi_source_format"] in {"fastq", "bam", "cram"}
                               or any(m["role"] in {"alignment", "reads_1"} for m in members))):
            raise ValueError("local_reference_required")
        try:
            with tempfile.TemporaryDirectory() as scratch:
                restored = archive.restore(manifest, Path(scratch) / "originals")
                info, path, digest, facts = rebuild(
                    parent, reader, original_digests(parent), restored, Path(stage), reference,
                )
        except AlignmentDependencyError as exc:
            return {k: v for k, v in exc.result.items() if k in {
                "status", "missing_library", "missing_libraries", "library", "ask_user", "install_command",
            }}
        with context_authority_lock():
            current = _selected(snapshot)
            registry = load_registry()
            context = load_context()
            user = _owner(registry, current)
            if current.get("agi_archive_sha256") != manifest or user["user_id"] != owner["user_id"]:
                raise ValueError("approved_active_snapshot_required")
            staged = DetachedSnapshot(info, path, digest, "reanalysis")
            run = register_detached(registry, staged, home)
            agi_id = run["agi_id"]
            _attach_agi_to_user(user, agi_id, make_active=True)
            context.update(active_agi_id=agi_id, active_user_id=user["user_id"])
            context.setdefault("agis", {})[agi_id] = run
            _grant_agi_access(
                context, agi_id, reason="User confirmed reanalysis of the approved archive.", basis="reanalysis_confirmed",
            )
            try:
                save_context_and_registry(context, registry)
            except BaseException:
                discard_unpublished_project(agi_id, home)
                raise
    return {"status": "completed", "agi_id": agi_id, "agi_snapshot_id": run["agi_snapshot_id"],
            "agi_parent_snapshot_id": snapshot, "original_bytes": "verified", "storage_mode": "complete", **facts}
