"""Bind exactly the user's selected originals to an authorized immutable AGI."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ...active_genome_index import archive
from ...active_genome_index.alignment import detect_paired_fastq
from ...active_genome_index.identity import source_content_sha256
from ...active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from ...active_genome_index.source_intake.detection import detect_source
from ...active_genome_index.source_intake.originals import hold_originals
from ..paths import expand_user_path
from .agi_access import active_accessible_agi_record
from .agi_originals import original_digests, placement_status, registered_originals
from .agi_registry import _register_agi_revision, require_registered_agi_revision
from .agi_retention import assessment
from .normalize import _now
from .storage import context_authority_lock, load_context, load_registry, save_context_and_registry


@dataclass(frozen=True, repr=False)
class Seal:
    manifest: str
    digests: tuple[str, ...]
    metrics: dict

    def bind(self, run):
        if set(self.digests) != set(original_digests(run)):
            raise ValueError("archive_membership_mismatch")
        run["agi_archive_sha256"] = self.manifest


def _selected(snapshot):
    run = active_accessible_agi_record()
    if not snapshot or not run or run.get("agi_snapshot_id") != snapshot:
        raise ValueError("approved_active_snapshot_required")
    record = require_registered_agi_revision(run)
    if record.get("agi_archive_sha256") != run.get("agi_archive_sha256"):
        raise ValueError("archive_membership_mismatch")
    return record


def selected_reader(snapshot):
    run = _selected(snapshot)
    reader = open_reader(run["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE, genome_build=run["genome_build"],
                         expected_snapshot_id=snapshot, expected_artifact_sha256=run["agi_artifact_sha256"])
    if not reader.complete or reader.readiness.get("agi_record_limit") is not None:
        raise ValueError("complete_snapshot_required")
    return run, reader


def _audit(key, digests, *, deep):
    data = archive.audit(key, deep=deep)
    if set(data.pop("source_digests")) != set(digests):
        raise ValueError("archive_membership_mismatch")
    data.pop("manifest_sha256")
    return data


def _seal(files, *, parent=None, inherited=(), reuse=None):
    manifest = archive.capture(files, parent=parent, reuse=reuse)
    digests = (*inherited, *(key for _, key in files))
    metrics = _audit(manifest, digests, deep=True)
    if reuse:
        metrics["reused"] = True
    return Seal(manifest, digests, metrics)


def prepare_retention(source, scope, nickname):
    """Take byte identities before intake. Recheck in the archive writer after parsing."""
    parent, inherited = None, []
    if isinstance(source, dict):
        if "base_agi_snapshot_id" in source:
            previous = _selected(source["base_agi_snapshot_id"])
            parent = previous.get("agi_archive_sha256")
            if not parent:
                raise ValueError("complete_parent_archive_required")
            inherited = original_digests(previous)
        paths = [expand_user_path(m["path"]) for m in source["members"]]
    else:
        paths = [source]
        detection = detect_source(source)
        if detection.source_format == "fastq" and not detection.member_name:
            pair = detect_paired_fastq(source)
            if not pair:
                raise ValueError("unverified_read_pair")
            paths = list(pair)
    files = {}
    for path in paths:
        if path.is_symlink():
            raise ValueError("symlink_original")
        key = source_content_sha256(path)
        files[path] = key
    scope.enter_context(archive.ensure_lease())

    def seal(result):
        from .agi_selection import _existing_owner

        registry = load_registry()
        slug = result["sample_slug"]
        digests = sorted(set(inherited).union(files.values()))
        _existing_owner(registry, {"agi_id": slug, "agi_member_digests": digests}, nickname,
                        require_explicit=isinstance(source, dict))
        current = registry.get("agis", {}).get(slug) or {}
        published = current.get("agi_path")
        path = (result.get("outputs") or {}).get("agi_path")
        reuse = None
        if current.get("agi_archive_sha256") and published and path and Path(published).resolve() == Path(path).resolve():
            revision = require_registered_agi_revision(current)
            reuse = revision.get("agi_archive_sha256")
            if reuse != current["agi_archive_sha256"] or digests != sorted(set(original_digests(current))):
                raise ValueError("archive_membership_mismatch")
        return _seal(list(files.items()), parent=parent, inherited=inherited, reuse=reuse)

    return seal


def archive_originals(snapshot, sources):
    run, _ = selected_reader(snapshot)
    registered = registered_originals(run) if sources == "registered_originals" else None
    paths = list(registered) if registered is not None else [expand_user_path(value) for value in sources]
    if any(path.is_symlink() for path in paths):
        raise ValueError("symlink_original")
    with archive.ensure_lease(), hold_originals(paths):
        files = [(path, source_content_sha256(path)) for path in paths]
        digests = original_digests(run)
        if (sorted(key for _, key in files) != sorted(digests)
                or (registered is not None and dict(files) != registered)):
            raise ValueError("archive_membership_mismatch")
        key = run.get("agi_archive_sha256")
        if key:
            seal = Seal(key, tuple(digests), _audit(key, digests, deep=True))
        else:
            seal = _seal(files)
        with context_authority_lock():
            current = _selected(snapshot)
            if registered is not None and registered_originals(current) != registered:
                raise ValueError("original_inventory_changed")
            registry = load_registry()
            context = load_context()
            record = registry["agis"][current["agi_id"]]
            seal.bind(record)
            record["updated_at"] = _now()
            _register_agi_revision(registry, record)
            context["agis"][record["agi_id"]] = record
            save_context_and_registry(context, registry)
    return {"status": "completed", "agi_snapshot_id": snapshot, "storage_mode": "complete", "archive": seal.metrics}


def require_archive(run):
    key = run.get("agi_archive_sha256")
    if not key:
        raise ValueError("original_bytes_not_retained")
    return key, _audit(key, original_digests(run), deep=False)


def extract_originals(snapshot, destination):
    with archive.ensure_lease():
        run = _selected(snapshot)
        key, inventory = require_archive(run)
        recovered = archive.restore(key, expand_user_path(destination))
        if set(recovered) != set(original_digests(run)):
            raise ValueError("archive_membership_mismatch")
    return {"status": "completed", "agi_snapshot_id": snapshot, "verified_source_count": inventory["source_count"]}


class ArchiveVerificationError(ValueError):
    """The analytical database passed verification, the archive did not."""


def verify_integrity(snapshot):
    run, reader = selected_reader(snapshot)
    facts = reader.verify_integrity(original_digests(run))
    key = run.get("agi_archive_sha256")
    if key:
        try:
            with archive.ensure_lease():
                facts["archive"] = _audit(key, original_digests(run), deep=True)
        except (archive.ArchiveError, ValueError, OSError) as exc:
            _selected(snapshot)
            raise ArchiveVerificationError(str(exc)) from None
    facts.update(assessment(reader, run["agi_source_format"], reader.retained_evidence(),
                            mode="complete" if key else "compact", verified_originals=bool(key)))
    _selected(snapshot)
    return {"status": "completed", "agi_snapshot_id": snapshot, "storage_mode": "complete" if key else "compact",
            "original_bytes": "verified" if key else "not_retained", "intake_source": placement_status(run), **facts}


def preservation_receipt(active, seal=None, *, agi_reader=None):
    readiness = active.get("active_genome_index_readiness") or {}
    ready = readiness.get("complete") and readiness.get("agi_record_limit") is None
    mode = active.get("storage_mode", "compact")
    result = {
        "storage_mode": mode, "analysis_snapshot": "ready" if ready else "incomplete",
        "original_bytes": "not_retained" if mode == "compact" else "not_checked",
        "original_count": (active.get("intake_source") or {}).get("original_count", 0),
    }
    if seal:
        result.update(original_bytes="verified", archive=seal.metrics)
    if ready:
        reader = agi_reader or open_reader(
            active["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE,
            expected_snapshot_id=active["agi_snapshot_id"],
            expected_artifact_sha256=active["agi_artifact_sha256"],
        )
        evidence = reader.retained_evidence()
        result["retained_evidence"] = evidence
        result["integrity"] = "not_checked"
        result.update(assessment(reader, active["agi_source_format"], evidence, mode=mode,
                                 verified_originals=bool(seal)))
    return result


def summary_receipt(run, agi_reader, combined):
    """Report the pinned revision independently of the location of its original files."""
    active = {
        "agi_source_format": run.get("agi_source_format"),
        "storage_mode": "complete" if run.get("agi_archive_sha256") else "compact",
        "active_genome_index_readiness": agi_reader.readiness,
        "intake_source": {"original_count": len(original_digests(run))},
    }
    receipt = preservation_receipt(active, agi_reader=agi_reader)
    # Repeated tables (such as read panels) already have a canonical home in combined_evidence.
    for key in combined:
        receipt.get("retained_evidence", {}).pop(key, None)
    return receipt


def _referenced_archives():
    from .agi_access import agi_access_approved
    from .storage import registry_path

    with context_authority_lock():
        if not registry_path().is_file():
            raise archive.ArchiveError("archive_registry_invalid")
        raw = load_registry()
        session = load_context()
        keys = set()
        for name, key in (("agis", "agi_id"), ("agi_revisions", "agi_snapshot_id")):
            for identifier, row in raw[name].items():
                if not isinstance(row, dict) or row.get(key) != identifier:
                    raise archive.ArchiveError("archive_registry_invalid")
                if row.get("agi_archive_sha256"):
                    if not agi_access_approved(row, context=session):
                        raise archive.ArchiveError("archive_maintenance_requires_all_grants")
                    keys.add(row["agi_archive_sha256"])
        return keys


def collect_archive(*, dry_run):
    return archive.collect(_referenced_archives, dry_run=dry_run)


def inspect_reads(snapshot, member, region, limit, reference):
    from ...active_genome_index.archived_alignment import inspect
    with archive.ensure_lease():
        run, reader = selected_reader(snapshot)
        retained = reader.inspect_captured_reads(member, region, limit)
        archived_alignment = run.get("agi_source_format") in ("bam", "cram")
        if run.get("agi_source_format") == "multi" and run.get("agi_archive_sha256"):
            archived_alignment = any(row["member"] == member and row["role"] == "alignment"
                                     for row in reader.agi_member_sources())
        if retained is not None and (not run.get("agi_archive_sha256") or not archived_alignment or region == "unmapped"):
            _selected(snapshot)
            return {**retained, "member": member, "agi_snapshot_id": snapshot}
        key, _ = require_archive(run)
        fmt = run["agi_source_format"]
        digests = original_digests(run)
        if fmt == "multi":
            members = reader.agi_member_sources()
            if sorted(item["digest"] for item in members) != sorted(digests):
                raise ValueError("archive_membership_mismatch")
            chosen = next((item for item in members if item["member"] == member), None)
            if not chosen:
                raise ValueError("unknown_alignment_member")
            fmt, digest = chosen["format"], chosen["digest"]
        elif member == 0 and fmt in {"bam", "cram"} and len(digests) == 1:
            digest = digests[0]
        else:
            raise ValueError("alignment_member_required")
        data = inspect(key, digest, fmt, region, limit, expand_user_path(reference) if reference else None)
        _selected(snapshot)
        return {**data, "member": member, "agi_snapshot_id": snapshot}
