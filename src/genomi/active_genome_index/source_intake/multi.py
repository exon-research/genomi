"""One private, atomic AGI publication for a verified set of local files."""

from __future__ import annotations

from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile

from ...runtime.paths import ACTIVE_GENOME_INDEX_DB_NAME, genomi_data_root, shared_evidence_db_path
from .._agi_schema import SCHEMA_VERSION, _active_genome_index_build_lock, _upsert_metadata
from ..identity import mint_agi_snapshot_identity, source_content_sha256
from ..reader import ActiveGenomeIndexNeed, open_reader
from ..revisions import compute_agi_artifact_sha256
from .agi_store import _init_source_evidence_db
from .multi_alignment import AlignmentDependencyError
from .multi_parts import partitions, copy_partition
from .multi_plan import plan, manifest_digest
from .multi_records import write_tracks


def _private_json(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
        json.dump(data, out, sort_keys=True)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def _cached(target, stamp, digest, confirmed):
    if target.is_file() and stamp.is_file():
        saved = json.loads(stamp.read_text())
        if saved["artifact"] != compute_agi_artifact_sha256(target):
            raise ValueError("combined_artifact_changed")
        reader = open_reader(target, need=ActiveGenomeIndexNeed.REFERENCE)
        if reader.complete:
            data = reader.summary()["metadata"]
            if data.get("source_content_sha256") == digest and data.get("schema_version") == SCHEMA_VERSION:
                check = data["identity_check"]
                if check.get("confirmation_required_pair_count") and not confirmed:
                    raise ValueError("sample_identity_confirmation_required")
                return data["members"], check
    return None


def _compose(target, parts, items, checks, build, digest, manifest):
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / target.name
        copy_partition(parts[0].reader, staged)
        with closing(sqlite3.connect(staged)) as db:
            db.row_factory = sqlite3.Row
            db.execute("pragma journal_mode=delete")
            members = write_tracks(db, items, parts)
            identity = mint_agi_snapshot_identity(
                source_content_sha256=digest, genome_build=build, schema_version=SCHEMA_VERSION
            )
            # The base format still governs provider-specific record decoding.
            for key, value in {**identity, "source": str(manifest), "members": members,
                               "identity_check": checks, "source_kind": "multi_file",
                               "max_records": None}.items():
                _upsert_metadata(db, key, value)
            db.execute("delete from metadata where key in ('vcf_path','source_metadata','source_member')")
            db.commit()
        reader = open_reader(staged, need=ActiveGenomeIndexNeed.REFERENCE)
        if not reader.complete:
            raise ValueError("combined_index_incomplete")
        for m in items:
            if source_content_sha256(m.path) != m.digest:
                raise ValueError("member_changed_during_import")
        os.replace(staged, target)
        return members


def parse_multi(source, *, evidence_db, source_evidence_db, shared_evidence_db, reference_fasta,
                auto_reference_fasta, genome_build, force, max_records, parallel_workers, publication_scope):
    if max_records is not None:
        raise ValueError("combined_import_requires_uncapped_sources")
    items, build = plan(source, genome_build)
    confirmed = source.get("confirm_same_sample", False)
    reference = Path(reference_fasta).resolve(strict=True) if reference_fasta else None
    if any(m.role in {"alignment", "reads_1"} for m in items) and not reference:
        if not auto_reference_fasta:
            raise ValueError("local_reference_required")
        from .reference import installed_reference_fasta
        dependency = installed_reference_fasta(build)
        if dependency["status"] != "installed":
            return dependency
        reference = Path(dependency["reference_fasta"])
    ref_digest = source_content_sha256(reference) if reference else None
    digest = manifest_digest(items, build, ref_digest)
    slug = "multi-sha256-" + digest
    project = genomi_data_root() / slug
    work = project / "work"
    manifest = project / "members.json"
    target = work / ACTIVE_GENOME_INDEX_DB_NAME
    stamp = work / "publication.json"
    project.mkdir(mode=0o700, parents=True, exist_ok=True)
    work.mkdir(mode=0o700, exist_ok=True)
    with ExitStack() as local:
        (publication_scope or local).enter_context(_active_genome_index_build_lock(target.with_suffix(".intake")))
        cached = None if force else _cached(target, stamp, digest, confirmed)
        if cached:
            members, checks = cached
        else:
            checkpoints = work / "partitions"
            checkpoints.mkdir(mode=0o700, exist_ok=True)
            try:
                parts, checks = partitions(items, checkpoints, build, reference, parallel_workers, confirmed, force)
            except AlignmentDependencyError as exc:
                return {k: v for k, v in exc.result.items() if k in {
                    "status", "missing_library", "missing_libraries", "library", "ask_user", "install_command"
                }}
            members = _compose(target, parts, items, checks, build, digest, manifest)
            _private_json(stamp, {"artifact": compute_agi_artifact_sha256(target)})
            shutil.rmtree(checkpoints)
        if reference and source_content_sha256(reference) != ref_digest:
            raise ValueError("reference_changed_during_import")
        _private_json(manifest, {
            "source": {"members": [m.descriptor() for m in items], "confirm_same_sample": confirmed},
            "build": build, "reference_digest": ref_digest,
            "digests": [m.digest for m in items],
        })
        db = Path(evidence_db) if evidence_db else project / "evidence" / "evidence.sqlite"
        db.parent.mkdir(parents=True, exist_ok=True)
        shared = Path(shared_evidence_db) if shared_evidence_db else shared_evidence_db_path()
        _init_source_evidence_db(db, manifest, source_format="multi",
                                 source_evidence_db=source_evidence_db, shared_evidence_db=shared)
        return {
            "status": "completed", "workflow_area": "active-genome-index",
            "source": str(manifest), "source_format": "multi", "source_kind": "multi_file",
            "genome_build": build, "sample_slug": slug, "project_dir": str(project), "work_dir": str(work),
            "reference_dir": str(project / "reference"), "evidence_dir": str(db.parent),
            "reference_fasta": str(reference) if reference else None,
            "evidence_db": str(db), "shared_evidence_db": str(shared),
            "members": members, "identity_check": checks, "outputs": {"agi_path": str(target)},
            "steps": [{"step": "combine_genome_files", "result": {"status": "cached" if cached else "completed"}}],
        }
