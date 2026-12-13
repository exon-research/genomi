"""Compare AGI 12 with plain INFO on synthetic native read and bundle inputs.

Run from the checkout with project test dependencies, bgzip, samtools, bcftools
and minimap2. Only the fixture constructors are imported from the tests. The
native processing pipeline runs unchanged. A second index reads the exact same
derived VCF, avoiding differences in caller timestamps, paths and commands.
"""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import tempfile
from unittest.mock import patch

import duckdb
import pysam

from genomi.active_genome_index import _agi_schema
from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.active_genome_index.agi_info import InfoReader
from genomi.active_genome_index.genotype_qc import assess_region_callability_from_agi
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.operations import call_operation
from genomi.operations.registry.agi_access import open_agi

from tests.support.active_genome_index.contract_fixtures import ActiveGenomeIndexContractFixtureMixin, LOCUS_MODEL
from tests.test_active_genome_index_sequencing_e2e import (
    ActiveGenomeIndexSequencingE2ETests,
    SYNTHETIC_ALT_READ_COUNT,
)


class Fixtures(ActiveGenomeIndexContractFixtureMixin):
    """Replace the mock-only BAM placeholder and short reads with real fixture files."""

    def __init__(self, root):
        native = ActiveGenomeIndexSequencingE2ETests()
        self.reference, pos, ref, alt, sequence = native._reference_and_variant(root)
        start, read = native._alt_read(sequence, pos=pos, alt=alt)
        # More than one substitution makes the INFO block decision meaningful.
        self.expected = {pos: (ref, alt)}
        bases = list(read)
        for index in (50, 90, 130, 210, 250, 290, 330, 370):
            base = bases[index]
            bases[index] = base.translate(str.maketrans("ACGT", "GTAC"))
            self.expected[start + index + 1] = (base, bases[index])
        self.read = "".join(bases)
        self.bam = root / "reads.bam"
        native._write_bam(self.bam, start=start, read=self.read)

    def _fastq_record_bytes(self):
        return "".join(
            f"@alt{i}\n{self.read}\n+\n{'I' * len(self.read)}\n" for i in range(SYNTHETIC_ALT_READ_COUNT)
        ).encode()

    def sources(self, root):
        yield "bam", "bam", self.bam
        for suffix, writer in (("zip", self._write_zip_member), ("tar", self._write_tar_member)):
            name = "reads.zip" if suffix == "zip" else "reads.tar.gz"
            yield "bam_" + suffix, "bam", writer(root / name, "reads/reads.bam", self.bam.read_bytes())
        yield "fastq_pair", "fastq", self._write_fastq_pair_sources(root / "reads_R1_001.fastq")
        yield "fastq", "fastq", self._write_fastq_sources(root / "reads_R1_001.fastq.gz")
        for i in (1, 2):
            with pysam.BGZFile(str(root / f"reads_{i}.fq.bgz"), "wb") as file:
                file.write(self._fastq_record_bytes())
        yield "fastq_bgzf", "fastq", root / "reads_1.fq.bgz"
        yield "fastq_zip", "fastq", self._write_fastq_zip_sources(root / "reads")
        yield "fastq_tar", "fastq", self._write_fastq_tar_sources(root / "reads")
        for name, fmt, writer in self._source_cases():
            if fmt == "genome":
                yield name, fmt, writer(root / name)
        bundle = self._write_genome_bundle_dir(root / "nested.genome")
        for prefix, name in (("nested.genome/", "genome_zip"), ("", "genome_root_zip")):
            members = [(prefix + str(p.relative_to(bundle)), p.read_bytes()) for p in bundle.rglob("*") if p.is_file()]
            yield name, "genome", self._write_zip_members(root / f"{name}.zip", members)
        # Standard bundle IDs are short enough to exercise the plain-text fallback.
        parquet = next(path for path in bundle.rglob("*.parquet") if path.is_file())
        with closing(duckdb.connect()) as db:
            db.execute("create table calls as select * from read_parquet(?, hive_partitioning=false)", [str(parquet)])
            db.execute("update calls set variant_id = repeat('synthetic-', 64) || variant_id")
            db.execute("copy calls to ? (format parquet)", [str(parquet)])
        yield "genome_long_ids", "genome", bundle


def capture(reader, work):
    """Inspect every logical column and compare the ordered downstream results."""
    assert reader.complete
    with reader.connect() as db:
        decode = InfoReader(db)
        records = []
        packed = 0
        for row in db.execute("select * from records order by offset, sample_index"):
            record = dict(row)
            packed += isinstance(record["info"], int)
            record["info"] = decode(record["info"])
            records.append(record)
        headers = list(map(tuple, db.execute("select * from source_header_lines order by line_number")))
        stats = list(map(tuple, db.execute("select * from stats order by key")))
        blocks, payload = db.execute("select count(*),coalesce(sum(length(payload)),0) from info_blocks").fetchone()
    assert records and headers
    sizes = dict(
        db_bytes=reader.agi_path.stat().st_size,
        packed=packed, blocks=blocks, payload_bytes=payload,
        info_bytes=sum(len(r["info"].encode()) for r in records),
    )
    sites = [(r["chrom"], r["pos"]) for r in records] + [("1", 999)]
    targets = [*reversed(sites), *(r["rsid"] for r in records if r["rsid"]), "rsMissing", sites[0]]
    panel = [
        dict(chrom=r["chrom"], pos=r["pos"], reference_allele=r["ref"], effect_allele=r["alt"],
             other_allele=r["ref"], effect_weight=1, variant_index=i)
        for i, r in enumerate(records)
    ]
    callability = assess_region_callability_from_agi(
        reader.agi_path, "1:1-1000", genome_build="GRCh37", evidence_db=work / "audit.sqlite"
    )
    callability.pop("agi_path")
    result = dict(
        records=records, headers=headers, stats=stats, scope=reader.callset_scope(),
        states=reader.classify_site_calls(sites), coverage=reader.coverage("1", 1, 1000),
        callability=callability, dosage=reader.dosage_for_variants(panel),
        anchors=reader.query_anchors(targets), passing=reader.query_anchors(targets, pass_only=True),
        ranked=reader.query_interval_variants([("1", 1, 1000), ("chr1", 1, 500)], skip=0, limit=len(records)),
        support=[reader.resolve_locus_genotype(r["chrom"], r["pos"], r["ref"], r["alt"]) for r in records],
    )
    return result, sizes


def check_case(name, fmt, source, inputs, work):
    params = dict(source=str(source), genome_build="GRCh37", force=True, parallel_workers=1)
    if fmt != "genome":
        params["reference_fasta"] = str(inputs.reference)

    def build():
        parsed = call_operation("genomi.parse_source", params)
        assert parsed["status"] == "completed" and parsed["source_format"] == fmt
        reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="synthetic storage audit")
        return parsed["outputs"], reader

    outputs, reader = build()
    packed, size = capture(reader, work)
    records = packed["records"]
    if fmt == "genome":
        assert [(r["rsid"], r["pos"], r["ref"], r["alt"], r["genotype"]) for r in records] == [
            (r["rsid"], r["pos"], r["ref"], r["alt"], r["vcf_gt"]) for r in LOCUS_MODEL
        ]
    else:
        derived = Path(outputs["derived_vcf"])
        assert {r["pos"]: (r["ref"], r["alt"]) for r in records} == inputs.expected
        assert all(r["genotype"] == "1/1" for r in records)
        if fmt == "fastq":
            assert Path(outputs["aligned_bam"]).is_file()
        lines = derived.read_text().splitlines()
        assert [line for _, line in packed["headers"]] == [line for line in lines if line.startswith("#")]
        restored = [
            "\t".join(str(row[key]) if row[key] is not None else "." for key in (
                "chrom", "pos", "rsid", "ref", "alt", "qual", "filter", "info", "format", "sample"
            )) for row in records
        ]
        assert restored == [line for line in lines if not line.startswith("#")]
    assert all(d["status"] == "matched" for d in packed["dosage"])
    assert packed["states"][-1]["state"] == "no_record"
    if fmt != "genome" or name == "genome_long_ids":
        assert size["packed"] == len(records) and size["blocks"] > 0
    else:
        assert size["packed"] == size["blocks"] == 0
    # Rebuild under the same schema. Bypass only INFO packing, without invoking
    # a second native caller or retaining a second copy of the source reads.
    with patch.object(_agi_schema, "pack_info", side_effect=lambda db, values: list(values)) as bypass:
        if fmt == "genome":
            _, plain_reader = build()
        else:
            path = work / "plain.sqlite"
            create_active_genome_index(
                derived, path, genome_build="GRCh37", parallel_workers=1, source_format=fmt,
            )
            plain_reader = open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)
        assert bypass.called
    plain, control = capture(plain_reader, work)
    assert control["blocks"] == control["packed"] == 0
    for key in packed:
        assert packed[key] == plain[key], (name, key)
    print(json.dumps(dict(
        case=name, rows=len(records), headers=len(packed["headers"]), plain_db_bytes=control["db_bytes"],
        dosage_matched=sum(d["status"] == "matched" for d in packed["dosage"]),
        callability=packed["callability"]["callability_status"], **size,
    )), flush=True)
    return len(records), size["packed"]


def main():
    for tool in ("bgzip", "samtools", "bcftools", "minimap2"):
        if not shutil.which(tool):
            raise RuntimeError(f"Required native program unavailable: {tool}")
    if not __debug__:
        raise RuntimeError("Assertions are required for this audit")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        with patch.dict(os.environ, HOME=temp, GENOMI_SESSION_ID="synthetic-sequencing",
                        GENOMI_CONTEXT="", GENOMI_MCP_BACKGROUND="0", SQLITE_TMPDIR=temp, TMPDIR=temp):
            fixtures = Fixtures(root)
            totals = {}
            for name, fmt, source in fixtures.sources(root):
                work = root / name
                work.mkdir()
                os.environ["GENOMI_HOME"] = str(work / "db")
                totals[name] = check_case(name, fmt, source, fixtures, work)
            assert set(fixtures._sequencing_source_case_formats()) <= set(totals)
            print(json.dumps(dict(cases=len(totals), rows=sum(r for r, _ in totals.values()),
                                  packed=sum(p for _, p in totals.values()))))


if __name__ == "__main__":
    main()
