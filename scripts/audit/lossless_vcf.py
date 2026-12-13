"""Compare public VCF data lines, sample labels, headers and compact reader results."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from genomi.active_genome_index.reader import ActiveGenomeIndexNeed
from genomi.operations import call_operation
from genomi.operations.registry.agi_access import open_agi
from scripts.audit.packed_vcf import Pin
from scripts.audit.storage import compare_lines


def check_file(path, expected):
    with path.open("rb") as handle:
        sha = hashlib.file_digest(handle, "sha256").hexdigest()
    if sha != expected:
        raise ValueError("Only pinned public fixtures are permitted")
    print(json.dumps(dict(source=path.name, sha256=sha)), flush=True)


def inspect(path, root):
    import pysam

    os.environ.update(GENOMI_HOME=str(root / "agi"), GENOMI_CONTEXT="", GENOMI_SESSION_ID="public-vcf-audit",
                      GENOMI_MCP_BACKGROUND="0")
    call_operation("genomi.parse_source", dict(source=str(path), genome_build="GRCh37"))
    agi = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="checking public VCF records")
    if not agi.complete or len(agi.header().samples) != 1:
        raise AssertionError("Expected a complete single sample callset")
    header = agi.header()
    with pysam.BGZFile(str(path), "rb") as source:
        for line in [*header.meta, "\t".join(header.columns)]:
            if source.readline() != line.encode():
                raise AssertionError("Header differs")
        if source.readline().startswith(b"#"):
            raise AssertionError("Stored header is incomplete")
    print(json.dumps(dict(sample=header.samples[0], header_lines=len(header.meta)+1,
                          agi_bytes=agi.agi_path.stat().st_size)), flush=True)
    compare_lines(agi, path)
    pin = Pin.create(path, root / "projected", layout="registered")
    with agi.connect() as db:
        stride = max(1, pin.rows // 256)
        sites = [tuple(db.execute("select chrom, pos from records where rowid=?", (n,)).fetchone())
                 for n in range(1, pin.rows+1, stride)][:256]
        names = [r[0].split(";")[0] for r in db.execute(
            "select rsid from records where rsid is not null order by rowid limit 256")]
    windows = [(c, p-1, p+100) for c, p in sites]
    panel = [dict(chrom=c, pos=p, variant_index=i, effect_allele="G", other_allele="A",
                  reference_allele="A", effect_weight=1) for i, (c, p) in enumerate(sites)]
    with pin.open() as compact:
        results = {}
        for method, inputs in [
            ("query_anchors", sites + names), ("classify_site_calls", sites),
            ("dosage_for_variants", panel), ("query_regions", windows),
        ]:
            expected = getattr(agi, method)(inputs)
            observed = getattr(compact, method)(inputs)
            if observed != expected:
                raise AssertionError(f"{method} differs")
            results[method] = len(expected)
    print(json.dumps(dict(rows=pin.rows, compact_bytes=sum(p.stat().st_size for p in pin.files),
                          matched=results)), flush=True)


def run(root, case):
    if case == "hg001":
        path = root / "hg001.vcf.gz"
        check_file(path, "1b4817526dcc249dd8e3aff48500ec8220bc865ba3743e62ba5468deda12fc61")
        with tempfile.TemporaryDirectory() as work:
            inspect(path, Path(work))
        return
    path = root / ("y.vcf.gz" if case == "y" else "kg.vcf.gz")
    if case == "y":
        check_file(path, "ca2b48249b546694a1647a39d0b1725502da8238df107984d29366f6a73baac0")
        samples = ["HG00101", "HG01879", "NA18507"]
    else:
        check_file(path, "5d52145d6e3be132dc19ff525af2ae2e792511e60c49c148cb8eee669f114c2c")
        samples = ["NA12878", "NA18525", "HG02057", "HG02568"]
    with tempfile.TemporaryDirectory() as cohort:
        # Read the large public cohort once. Per-sample views then recompute
        # AC/AN from the same four sample columns.
        selected = Path(cohort) / "selected.vcf.gz"
        subprocess.run(["bcftools", "view", "--no-version", "-s", ",".join(samples),
                        "-Oz", "-o", selected, path], check=True)
        for sample in samples:
            subset(selected, case, sample)


def subset(path, case, sample):
    with tempfile.TemporaryDirectory() as work:
        out = Path(work) / f"{sample}.vcf.gz"
        filters = [] if case == "y" else ["-c", "1:nref"]
        subprocess.run(["bcftools", "view", "--no-version", "-s", sample, *filters,
                        "-Oz", "-o", out, path], check=True)
        inspect(out, Path(work))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path)
    parser.add_argument("case", choices=("hg001", "y", "chr22"))
    args = parser.parse_args()
    run(args.public.resolve(), args.case)
