"""Synthetic, revision-pinned snapshots for offline AGI maintenance tests."""

from contextlib import closing
import json
from pathlib import Path
import zlib

from genomi.active_genome_index._agi_schema import SCHEMA_VERSION, _upsert_metadata
from genomi.active_genome_index.active_genome_index import connect_existing, create_active_genome_index
from genomi.active_genome_index.identity import mint_agi_snapshot_identity
from genomi.active_genome_index.source_intake import parse_source
from genomi.runtime import context

ANNOTATION = "CSQ=" + "sample|evidence|" * 40


def _as_version(db, version):
    meta = {key: json.loads(value) for key, value in db.execute("select key,value from metadata")}
    if version != SCHEMA_VERSION:
        for key, value in mint_agi_snapshot_identity(
            source_content_sha256=meta["source_content_sha256"], genome_build=meta["genome_build"], schema_version=version
        ).items():
            _upsert_metadata(db, key, value)


def registered_snapshot(home: Path, *, version=11, edit=None, grant=True):
    home.mkdir(parents=True, exist_ok=True)
    source = home / "case.vcf"
    source.write_text(
        "##fileformat=VCFv4.2\n##reference=GRCh38\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n"
        f"1\t20\trs10;rs20\tA\tG\t.\tPASS\t{ANNOTATION}\tGT:DP:GQ:AD\t0/1:32:43:14,18\n"
        "1\t25\t.\tA\t<NON_REF>\t.\tPASS\tEND=87\tGT:DP:GQ\t0/0:26:42\n"
        "1\t93\trs93\tC\tT\t.\tPASS\t123\tGT:DP:GQ\t./.:0:0\n"
    )
    build = home / "index.sqlite"
    create_active_genome_index(source, build, genome_build="GRCh38")
    with closing(connect_existing(build)) as db:
        _as_version(db, version)
        if version < 12:
            # Older INFO values were either plain text or individual zlib streams.
            info = zlib.compress(ANNOTATION.encode()) if version in (10, 11) else ANNOTATION
            db.execute("update records set info=? where pos=20", (info,))
            db.execute("drop table info_blocks")
            db.execute("drop index records_multiple_ids_idx")
        if edit:
            edit(db)
        db.commit()
    run = context.set_active_agi_from_source(
        source, status="parsed", agi_path=build, genome_build="GRCh38", grant_access=grant, user_nickname="Case",
    )
    source.unlink()
    build.unlink()
    return run


def registered_group(home, *, alignment=False, edit=None, owner="Case", version=SCHEMA_VERSION, extra_calls=()):
    from tests.test_multi_intake import group, vcf

    inputs = [
        vcf(home / "case.vcf", "1 201 rs201 A G . PASS . GT:DP:GQ 0/1:30:60"),
        vcf(home / "event.vcf", "1 70 sv A <DEL> . PASS END=78;SVTYPE=DEL GT 0/1"),
    ]
    if extra_calls:
        inputs.append(vcf(home / "extra.vcf", *extra_calls))
    options = {}
    if alignment:
        from tests.test_multi_alignment import alignments

        fasta, bam, cram = alignments(home)
        options["reference_fasta"] = fasta
        inputs += [{"path": str(bam)}, {"path": str(cram)}]
    result = parse_source(group(*inputs), **options)
    build = Path(result["outputs"]["agi_path"])
    with closing(connect_existing(build)) as db:
        _as_version(db, version)
        db.execute("drop index agi_masks_region")
        if edit:
            edit(db)
        db.commit()
    run = context.set_active_agi_from_source(
        result["source"], status="parsed", operation_result=result, user_nickname=owner, grant_access=True,
    )
    for path in [result["source"], build, *options.values(), *(m["path"] for m in inputs)]:
        Path(path).unlink()
    return run


def stage_portable_version(monkeypatch, *, version=12, edit=None):
    """Generate an older synthetic index inside an otherwise genuine local package."""
    from genomi.active_genome_index import portable

    make = portable.make_snapshot

    def write(run, target):
        meta = make(run, target)
        identity = mint_agi_snapshot_identity(
            source_content_sha256=meta["source_content_sha256"], genome_build=meta["genome_build"],
            schema_version=version, build_revision=meta["agi_build_revision"],
        )
        with closing(connect_existing(target)) as db:
            for key, value in identity.items():
                _upsert_metadata(db, key, value)
            if edit:
                db.execute(edit)
            db.commit()
        return {**meta, **identity}

    monkeypatch.setattr(portable, "make_snapshot", write)
