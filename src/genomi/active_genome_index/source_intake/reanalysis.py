"""Recompute a fresh, independently verifiable snapshot from a sealed input set."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3

from .._agi_schema import _upsert_metadata
from ..identity import read_agi_snapshot_identity, source_content_sha256
from ..reader import ActiveGenomeIndexNeed, open_reader
from ..revisions import compute_agi_artifact_sha256
from .alignment_tracks import add_alignment_tracks
from .multi import _compose
from .multi_parts import _build_partition, copy_partition, partitions
from .multi_plan import plan


def _descriptors(digests, paths, members, fmt, mate):
    if sorted(set(digests)) != sorted(paths):
        raise ValueError("archive_membership_mismatch")
    if fmt == "multi":
        if sorted(item["digest"] for item in members) != sorted(paths):
            raise ValueError("archive_membership_mismatch")
        return [
            {"path": str(paths[m["digest"]]), "role": m["role"], **({"pair": m["pair"]} if m["pair"] else {})}
            for m in members
        ]
    if fmt == "fastq" and mate:
        if mate not in paths or len(paths) != 2:
            raise ValueError("ambiguous_archived_read_pair")
        return [{"path": str(p), "role": "reads_2" if key == mate else "reads_1"} for key, p in paths.items()]
    if len(paths) != 1:
        raise ValueError("archive_membership_mismatch")
    return [{"path": str(next(iter(paths.values())))}]


def rebuild(agi_run, agi_reader, digests, paths, folder: Path, reference: Path | None):
    fmt = agi_run["agi_source_format"]
    members = agi_reader.agi_member_sources()
    sources = _descriptors(digests, paths, members, fmt, agi_run.get("agi_mate_digest"))
    items, build = plan({"members": sources}, agi_run["genome_build"], reanalysis=True)
    if sorted(m.digest for m in items) != sorted(paths):
        raise ValueError("archive_membership_mismatch")
    if any(m.role in {"alignment", "reads_1"} for m in items) and not reference:
        raise ValueError("local_reference_required")
    ref_digest = source_content_sha256(reference) if reference else None
    prior_reference = agi_reader.summary()["metadata"].get("reference_content_sha256")
    if ref_digest and prior_reference and prior_reference != ref_digest:
        raise ValueError("reference_digest_mismatch")
    result = folder / "index.sqlite"
    if fmt == "multi":
        # The signed-off set is unchanged. Still rerun identity, build,
        # concordance and pair checks against the newly decoded records.
        parts, checks = partitions(items, folder, build, reference, None, True, True)
        _compose(result, parts, items, checks, build, agi_run["source_content_sha256"], None,
                 managed=False, base=None, ref_digest=ref_digest, reference=reference)
    else:
        primary = next(m for m in items if m.role != "reads_2")
        if primary.detection.source_format != fmt:
            raise ValueError("archived_format_mismatch")
        # A single callset keeps all rows, including any structural calls.
        primary.mixed = False
        part = _build_partition(primary, items, folder / "partition", build, reference, None, True)
        copy_partition(part.reader, result)
        if part.alignment:
            pair = None
            if fmt == "fastq":
                from .targeted import mates
                pair, _ = mates(primary, items, folder / "partition")
            add_alignment_tracks(result, part.alignment, reference, fastq_paths=pair, build=build)
    if reference and ref_digest != source_content_sha256(reference):
        raise ValueError("reference_changed_during_import")
    for m in items:
        if source_content_sha256(m.path) != m.digest:
            raise ValueError("member_changed_during_import")
    snapshot = agi_run["agi_snapshot_id"]
    with closing(sqlite3.connect(result)) as db:
        db.execute("pragma journal_mode=delete")
        db.execute("delete from metadata where key in ('source','vcf_path','source_member','source_metadata')")
        _upsert_metadata(db, "agi_parent_snapshot_id", snapshot)
        db.commit()
    identity = read_agi_snapshot_identity(result)
    artifact = compute_agi_artifact_sha256(result)
    fresh = open_reader(result, need=ActiveGenomeIndexNeed.REFERENCE, expected_snapshot_id=identity["agi_snapshot_id"],
                        expected_artifact_sha256=artifact, genome_build=build)
    if not fresh.complete:
        raise ValueError("reanalysis_incomplete")
    checked = fresh.for_personal_evidence().verify_integrity(digests)
    metadata = {**identity, "agi_parent_snapshot_id": snapshot, "agi_member_digests": sorted(set(digests)),
                **{k: agi_run[k] for k in ("agi_archive_sha256", "agi_source_format", "agi_source_kind",
                                           "agi_source_provider", "agi_mate_digest") if agi_run.get(k)}}
    return metadata, result, artifact, checked
