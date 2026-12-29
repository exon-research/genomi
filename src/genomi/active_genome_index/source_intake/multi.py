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
from .._agi_build import _guard_agi_rebuild
from .._agi_readiness import active_genome_index_readiness
from .._agi_schema import SCHEMA_VERSION, _active_genome_index_build_lock, _upsert_metadata
from ..import_space import ImportSpace, check_workspace, input_size
from ..identity import mint_agi_snapshot_identity, source_content_sha256
from ..reader import ActiveGenomeIndexNeed, open_reader
from ..revisions import compute_agi_artifact_sha256, immutable_agi_revision_path
from .agi_store import _ARRAY_ROW_VERSION, _BUNDLE_ROW_VERSION, _init_source_evidence_db
from .extension import approved_base
from .genome_bundle import add_bundle_declarations
from .multi_alignment import AlignmentDependencyError
from .multi_parts import partitions, copy_partition, needs_reference
from .multi_plan import plan, manifest_digest
from .multi_records import write_tracks
from .published import publish_staged_group, published_cache


def _private_json(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
        json.dump(data, out, sort_keys=True)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def _cached(target, stamp, digest, confirmed, *, managed, force, slug):
    published = published_cache(
        target, digest, agi_id=slug, agi_format="multi", force=force,
    ) if managed else None
    if force:
        _guard_agi_rebuild(target)
        return None
    # A failed registry write can leave a verified newer snapshot next to
    # the previous pin. Resume it after checking the pin, even after force.
    saved = json.loads(stamp.read_text()) if stamp.is_file() else {}
    pending = saved.get("agi_snapshot_id")
    if pending and not managed:
        return None
    path = immutable_agi_revision_path(target, pending) if pending else target
    if not saved or not path.is_file():
        if not published:
            return None
        path = published
    if path.is_symlink():
        raise ValueError("combined_artifact_changed")
    if path != published:
        if saved["artifact"] != compute_agi_artifact_sha256(path):
            raise ValueError("combined_artifact_changed")
        _guard_agi_rebuild(path)
    if not active_genome_index_readiness(path).get("complete"):
        return None
    data = open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE).summary()["metadata"]
    if path != target and path != immutable_agi_revision_path(target, data["agi_snapshot_id"]):
        raise ValueError("combined_artifact_changed")
    if data.get("source_content_sha256") != digest or data.get("schema_version") != SCHEMA_VERSION:
        return None
    check = data["identity_check"]
    if check.get("confirmation_required_pair_count") and not confirmed:
        raise ValueError("sample_identity_confirmation_required")
    return data["members"], check, path, data["agi_snapshot_id"]


def _compose(target, parts, items, checks, build, digest, manifest, *, managed, base, ref_digest, reference=None):
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / target.name
        copy_partition(base.reader if base else parts[0].reader, staged)
        with closing(sqlite3.connect(staged)) as db:
            check_workspace(db)
            db.row_factory = sqlite3.Row
            # Only this disposable stage is mutable. A rollback journal
            # could duplicate an entire parent during a large update.
            db.execute("pragma journal_mode=off")
            db.execute("pragma temp_store=memory")
            members = write_tracks(db, items, parts, base=base)
            from .projection import project_members
            project_members(db, items, parts, reference, Path(tmp))
            identity = mint_agi_snapshot_identity(
                source_content_sha256=digest, genome_build=build, schema_version=SCHEMA_VERSION
            )
            # The base format still governs provider-specific record decoding.
            for key, value in {**identity, "source": str(manifest), "members": members,
                               "identity_check": checks, "source_kind": "multi_file",
                               "max_records": None}.items():
                _upsert_metadata(db, key, value)
            if any(m.role == "array" for m in items):
                _upsert_metadata(db, "array_row_version", _ARRAY_ROW_VERSION)
            if any(m.role == "genome" for m in items):
                add_bundle_declarations(db)
                _upsert_metadata(db, "bundle_row_version", _BUNDLE_ROW_VERSION)
            if base:
                _upsert_metadata(db, "agi_parent_snapshot_id", base.snapshot)
            if ref_digest:
                _upsert_metadata(db, "reference_content_sha256", ref_digest)
            signatures = dict(base.read_signatures) if base else {}
            signatures.update({str(m.ordinal): m.read_signature for m in items if m.read_signature})
            if signatures:
                _upsert_metadata(db, "agi_read_signatures", signatures)
            db.execute("""delete from metadata where key in (
                'vcf_path','source_metadata','source_member','agi_origin_snapshot_id','agi_origin_artifact_sha256',
                'agi_alignment_sample','agi_alignment_contigs','agi_member_digests','agi_mate_digest','agi_archive_sha256','agi_source_format','agi_source_kind',
                'agi_source_provider')""")
            db.commit()
        reader = open_reader(staged, need=ActiveGenomeIndexNeed.REFERENCE)
        if not reader.complete:
            raise ValueError("combined_index_incomplete")
        for m in items:
            if source_content_sha256(m.path) != m.digest:
                raise ValueError("member_changed_during_import")
        from ..import_space import finish_workspace
        finish_workspace()
        snapshot_id = identity["agi_snapshot_id"]
        if managed and not target.exists():
            path = publish_staged_group(staged, target, snapshot_id)
        else:
            os.replace(staged, target)
            path = target
        return members, path, snapshot_id


def _clear_staged_panels(items):
    for item in items:
        if item.read_panel:
            item.read_panel.unlink(missing_ok=True)


def parse_multi(source, *, evidence_db, source_evidence_db, shared_evidence_db, reference_fasta,
                auto_reference_fasta, genome_build, force, max_records, parallel_workers, publication_scope,
                limit_workspace_to_input=False):
    if max_records is not None:
        raise ValueError("combined_import_requires_uncapped_sources")
    snapshot = source.get("base_agi_snapshot_id")
    base = None
    if "base_agi_snapshot_id" in source:
        if publication_scope is None:
            raise ValueError("approved_active_snapshot_required")
        base = approved_base(snapshot)
    items, build = plan(source, genome_build, prior_build=base.build if base else None)
    if base:
        if set(base.digests).intersection(m.digest for m in items):
            raise ValueError("member_already_indexed")
        base.validate(items)
        offset = 1 + max(m.ordinal for m in base.members)
        for item in items:
            item.ordinal += offset
    if publication_scope is not None:
        from .originals import hold_originals

        publication_scope.enter_context(hold_originals(m.path for m in items))
        if any(not m.path.exists() for m in items):
            raise ValueError("original_unavailable")
    confirmed = source.get("confirm_same_sample", False)
    reference = Path(reference_fasta).resolve(strict=True) if reference_fasta else None
    if not reference:
        required = needs_reference(items, base)
        if required and not auto_reference_fasta:
            raise ValueError("local_reference_required")
        if auto_reference_fasta and (required or any(m.role == "reads_1" for m in items)):
            from .reference import installed_reference_fasta
            dependency = installed_reference_fasta(build)
            if dependency["status"] == "installed":
                reference = Path(dependency["reference_fasta"])
            elif required:
                return dependency
    ref_digest = source_content_sha256(reference) if reference else None
    if base and ref_digest and base.reference_digest and ref_digest != base.reference_digest:
        raise ValueError("reference_digest_mismatch")
    from .targeted import panel_key
    panel = panel_key(build) if any(m.role in ("reads_1", "alignment") for m in items) else None
    digest = manifest_digest(items, build, ref_digest, base_snapshot=snapshot, read_panel=panel)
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
        managed = publication_scope is not None
        total = input_size(m.path for m in items)
        reads = sum(m.path.stat().st_size for m in items if m.role in {"reads_1", "reads_2", "alignment"})
        space = local.enter_context(ImportSpace(work, total, cap=limit_workspace_to_input or reads >= 64 << 20))
        cached = _cached(target, stamp, digest, confirmed, managed=managed, force=force, slug=slug)
        if cached:
            members, checks, path, snapshot_id = cached
        else:
            checkpoints = work / "partitions"
            checkpoints.mkdir(mode=0o700, exist_ok=True)
            local.callback(_clear_staged_panels, items)
            try:
                parts, checks = partitions(items, checkpoints, build, reference, parallel_workers, confirmed, force, base=base)
            except AlignmentDependencyError as exc:
                return {k: v for k, v in exc.result.items() if k in {
                    "status", "missing_library", "missing_libraries", "library", "ask_user", "install_command"
                }}
            check_workspace()
            if panel and panel_key(build) != panel:
                raise ValueError("read_panel_release_changed")
            members, path, snapshot_id = _compose(
                target, parts, items, checks, build, digest, manifest, managed=managed, base=base, ref_digest=ref_digest, reference=reference,
            )
            recovery = {"artifact": compute_agi_artifact_sha256(path)}
            if path != target:
                recovery["agi_snapshot_id"] = snapshot_id
            _private_json(stamp, recovery)
            shutil.rmtree(checkpoints)
        if reference and source_content_sha256(reference) != ref_digest:
            raise ValueError("reference_changed_during_import")
        lineage = {"base_agi_snapshot_id": snapshot} if base else {}
        _private_json(manifest, {
            "source": {"members": [m.descriptor() for m in items], "confirm_same_sample": confirmed, **lineage},
            **({"inherited_digests": base.digests} if base else {}),
            "build": build, "reference_digest": ref_digest,
            **({"read_panel": panel} if panel else {}),
            "digests": [m.digest for m in items],
        })
        db = Path(evidence_db) if evidence_db else project / "evidence" / "evidence.sqlite"
        db.parent.mkdir(parents=True, exist_ok=True)
        shared = Path(shared_evidence_db) if shared_evidence_db else shared_evidence_db_path()
        _init_source_evidence_db(db, manifest, source_format="multi",
                                 source_evidence_db=source_evidence_db, shared_evidence_db=shared)
        space.measure()
        storage = {"agi_snapshot_bytes": path.stat().st_size, "workspace_peak_bytes": space.peak}
        if all(m.path.is_file() for m in items):
            storage["added_file_bytes" if base else "original_file_bytes"] = sum(m.path.stat().st_size for m in items)
        selected = {m.ordinal: m.detection.member_name for m in items if m.detection.member_name}
        for member in members:
            if member["member"] in selected:
                member["source_member"] = selected[member["member"]]
        return {
            "status": "completed", "workflow_area": "active-genome-index", "storage": storage,
            **({"agi_parent_snapshot_id": snapshot, "inherited_member_count": len(base.members)} if base else {}),
            "source": str(manifest), "source_format": "multi", "source_kind": "multi_file",
            "genome_build": build, "sample_slug": slug, "project_dir": str(project), "work_dir": str(work),
            "reference_dir": str(project / "reference"), "evidence_dir": str(db.parent),
            "reference_fasta": str(reference) if reference else None,
            "evidence_db": str(db), "shared_evidence_db": str(shared),
            "members": members, "identity_check": checks, "outputs": {"agi_path": str(path)},
            **({"read_panel_state": "missing_reference"} if panel and not reference else {}),
            "steps": [{"step": "combine_genome_files", "result": {
                "status": "cached" if cached else "completed",
                "agi_snapshot_id": snapshot_id, "active_genome_index_complete": True,
            }}],
        }
