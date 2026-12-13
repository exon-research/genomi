"""Offline invariance and abstention checks on a public GIAB interval."""

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from sources import FILES, _verify

NAME = "HG003_GRCh38_1_22_v4.2.1_benchmark.vcf.gz"
REGION = "chr8:15000000-16000000"


def extract(root):
    for name in (NAME, NAME + ".tbi"):
        _verify(root / name, FILES[name]["sha256"])
    raw = subprocess.check_output(
        [
            "bcftools",
            "query",
            "-r",
            REGION,
            "-f",
            "%POS\t%REF\t%ALT[\t%GT\t%TGT]\n",
            str(root / NAME),
        ],
        text=True,
    )
    rows = []
    for line in raw.splitlines():
        pos, ref, alt, gt, decoded = line.split("\t")
        if not re.fullmatch(r"[0-9]+/[0-9]+", gt) or not re.fullmatch(
            "[ACGT]+/[ACGT]+", decoded
        ):
            raise ValueError(
                "This check requires fully called unphased diploid sequence alleles"
            )
        rows.append((int(pos), ref, alt.split(","), gt, decoded.split("/")))
    if not rows or len({r[0] for r in rows}) != len(rows):
        raise ValueError("Expected a nonempty interval with one record per anchor")
    return rows


def project(rows, mode):
    yield "##fileformat=VCFv4.5\n##reference=GRCh38\n##contig=<ID=chr8,length=145138636>\n"
    yield "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tRESEARCH\n"
    for pos, ref, alts, gt, _ in rows:
        if mode == "equivalent":
            # Change notation, keeping the encoded copies in their original order.
            remap = [0, *range(len(alts), 0, -1)]
            gt = "/" + "/".join(str(remap[int(index)]) for index in gt.split("/"))
            ref, alts = ref.lower(), [a.lower() for a in reversed(alts)]
        elif mode == "invalid_copy":
            gt = f"{gt.split('/')[0]}/{len(alts) + 1}"
        yield f"chr8\t{pos}\t.\t{ref}\t{','.join(alts)}\t.\tPASS\t.\tGT:DP:GQ\t{gt}:30:90\n"


def check(rows, mode, home):
    from genomi.active_genome_index.active_genome_index import ActiveGenomeIndexNeed
    from genomi.active_genome_index.read_scope import agi_read_scope
    from genomi.operations import call_operation
    from genomi.operations.registry.agi_access import open_agi

    source = home / "projection.vcf"
    source.write_text("".join(project(rows, mode)))
    call_operation(
        "genomi.parse_source", {"source": str(source), "genome_build": "GRCh38"}
    )
    sites = [("8", pos) for pos, *_ in rows]
    targets = [
        (pos, ref, alt, bases) for pos, ref, alts, gt, bases in rows for alt in alts
    ]
    with agi_read_scope():
        reader = open_agi(
            need=ActiveGenomeIndexNeed.REFERENCE, action="checking public VCF calls"
        )
        calls = reader.classify_site_calls(sites)
        doses = reader.dosage_for_variants(
            [
                dict(
                    variant_index=i,
                    chrom="8",
                    pos=pos,
                    effect_allele=alt,
                    effect_weight=1,
                )
                for i, (pos, _, alt, _) in enumerate(targets)
            ]
        )
        state = "no_call" if mode == "invalid_copy" else "called"
        states = sum(
            call["state"] == state for _, call in zip(rows, calls, strict=True)
        )
        support = dosage = 0
        for (pos, ref, alt, bases), dose in zip(targets, doses, strict=True):
            result = reader.resolve_locus_genotype("8", pos, ref, alt)
            obs = result["sample_observation"]
            if mode == "invalid_copy":
                support += (
                    result["support_status"] == "no_call"
                    and obs["alt_allele_count"] is None
                    and not obs["reference_call_supported"]
                )
                dosage += dose["status"] == "missing"
            else:
                support += obs["allele_bases"] == bases and obs[
                    "alt_allele_count"
                ] == bases.count(alt)
                dosage += dose.get("effect_allele_dosage") == bases.count(alt)
    return {
        "state": [states, len(rows)],
        "support": [support, len(targets)],
        "dosage": [dosage, len(targets)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    args = parser.parse_args()
    rows = extract(args.data)
    failed = False
    for mode in ("original", "equivalent", "invalid_copy"):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                GENOMI_HOME=tmp,
                GENOMI_SESSION_ID="public-gt-check",
                GENOMI_CONTEXT="",
                GENOMI_MCP_BACKGROUND="0",
            ),
        ):
            checks = check(rows, mode, Path(tmp))
            print(json.dumps({mode: checks}), flush=True)
            failed |= any(a != b for a, b in checks.values())
    raise SystemExit(int(failed))


if __name__ == "__main__":
    main()
