"""Extract a portable read panel while input files are still available."""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile

from ...runtime.libraries import manager
from .. import read_capture, read_review
from ..import_space import check_workspace
from .sample_identity import SampleEvidence


def panel_key(build):
    from ...capabilities.rare_variants import acmg_secondary_findings
    from .projection import method
    return {"projection": method(), "cftr": "tg_poly_t", "secondary_findings": acmg_secondary_findings.LIST_VERSION,
            "selection": "record_specific_alleles", "clinvar": manager.installed_clinvar_digest(build)}


def _targets(folder, build):
    from ...capabilities.rare_variants.secondary_scope import inventory
    from ...evidence.store.clinvar_compaction import bind_installed_clinvar

    name = f"clinvar-{build.lower()}"
    digest = manager.installed_clinvar_digest(build)
    if not digest:
        return [], {"library": name, "state": "missing"}
    # Use the shared public import through a short-lived local binding.
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp) / "panel.sqlite"
        bind_installed_clinvar(path, build)
        listed = inventory(path, build).listed
    if manager.installed_clinvar_digest(build) != digest:
        raise ValueError("read_panel_release_changed")
    return sorted(set().union(*listed.values())), {"library": name, "state": "installed", "sha256": digest}


def mates(item, items, folder):
    if item.detection.member_name:
        from .sequencing import _resolve_fastq_pair
        paths = _resolve_fastq_pair(item.path, detection=item.detection, work_dir=folder, force=True)
        return list(map(str, paths)), item.ordinal
    mate = next(m for m in items if m.role == "reads_2" and m.pair == item.pair)
    return [str(item.path), str(mate.path)], mate.ordinal


def collect(db, member, mate, paths, reader, reference, folder, *, verified_alignment=False):
    import pysam
    from ..alignment_reference import local_file
    reference = local_file(Path(reference))
    index = Path(f"{reference}.fai")
    if not index.is_file() or index.stat().st_mtime_ns < reference.stat().st_mtime_ns:
        pysam.faidx(str(reference))
    targets, library = _targets(folder, reader.genome_build)
    capture = read_capture.Capture(db, member)
    report, rows = read_review.review(reader, targets, paths, reference, capture=capture,
                                      verified_alignment=verified_alignment)
    report["panel_key"] = panel_key(reader.genome_build)
    capture.finish(mate, report, rows, library)
    check_workspace()
    return capture.fingerprint


def partition(item, items, folder, reader, reference, *, verified_alignment=False):
    # Private stage is never reused after interruption or failed sample verification.
    folder.mkdir(mode=0o700, exist_ok=True)
    paths, mate = mates(item, items, folder)
    with tempfile.NamedTemporaryFile(dir=folder, suffix=".sqlite", delete=False) as stage:
        item.read_panel = Path(stage.name)
    try:
        with closing(sqlite3.connect(item.read_panel)) as db, db:
            check_workspace(db)
            db.execute("pragma journal_mode=off")
            observed = collect(db, item.ordinal, mate, paths, reader, reference, folder,
                               verified_alignment=verified_alignment)
            if not verified_alignment:
                item.fingerprint = observed
    except BaseException:
        item.read_panel.unlink(missing_ok=True)
        raise
    return SampleEvidence(None, item.role, item.fingerprint)


def transfer(db, item):
    read_capture.initialize(db)
    with closing(sqlite3.connect(item.read_panel)) as source:
        for name in sorted(read_capture.TABLES):
            rows = source.execute(f"select * from {name}")
            cols = ",".join("?" for _ in rows.description)
            db.executemany(f"insert into {name} values({cols})", rows)
    check_workspace()
