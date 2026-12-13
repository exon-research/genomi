"""Time bulk reference-span lookups on a synthetic gVCF with known coverage."""

import json
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)
from genomi.active_genome_index.read_scope import agi_read_scope


def measure(reader, count):
    sites = [("7", i * 80 + 3) for i in range(count)]
    targets = [
        dict(
            variant_index=i,
            chrom=chrom,
            pos=pos,
            effect_allele="C",
            other_allele="A",
            reference_allele="A",
            effect_weight=1,
        )
        for i, (chrom, pos) in enumerate(sites)
    ]
    dosage_times, state_times = [], []
    for _ in range(3):
        start = perf_counter()
        doses = reader.dosage_for_variants(targets)
        dosage_times.append(perf_counter() - start)
        if len(doses) != count or any(
            r.get("effect_allele_dosage") != 0 for r in doses
        ):
            raise ValueError("All panel sites should have zero alternate copies")
        start = perf_counter()
        calls = reader.classify_site_calls(sites)
        state_times.append(perf_counter() - start)
        if len(calls) != count or any(r["state"] != "called" for r in calls):
            raise ValueError("All panel sites should have a call")
    return dict(
        sites=count,
        dosage_seconds=median(dosage_times),
        state_seconds=median(state_times),
    )


def main():
    with tempfile.TemporaryDirectory() as tmp, agi_read_scope():
        path = Path(tmp) / "synthetic.g.vcf"
        agi_path = Path(tmp) / "panel.sqlite"
        path.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh38\n##contig=<ID=chr7,length=200000>\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            + "".join(
                f"chr7\t{pos}\t.\tA\t<NON_REF>\t60\tPASS\tEND={pos + 8}\tGT:DP:GQ\t0/0:31:78\n"
                for pos in range(1, 120001, 10)
            )
        )
        create_active_genome_index(path, agi_path, parallel_workers=1)
        reader = open_reader(agi_path, need=ActiveGenomeIndexNeed.REFERENCE)
        for count in (1, 1500):
            print(json.dumps(measure(reader, count)), flush=True)


if __name__ == "__main__":
    main()
