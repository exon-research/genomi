"""Measure a sparse and a dense panel against the same explicit synthetic blocks."""

from bisect import bisect_right
from pathlib import Path
import json
import random
import statistics
import tempfile
import time

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)


def measure(fn):
    ms = []
    for _ in range(5):
        start = time.process_time()
        value = fn()
        ms.append(1e3 * (time.process_time() - start))
    return value, round(statistics.median(ms[1:]), 3)


def run(root, size):
    path = root / "input.g.vcf"
    db = root / "index.sqlite"
    start = time.process_time()
    starts = [10 * i + 1 for i in range(size)]
    depths = [5 if i % 5 == 0 else 25 + i % 2 for i in range(size)]
    with path.open("w") as out:
        out.write("##fileformat=VCFv4.3\n")
        out.write("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSample\n")
        for pos, depth in zip(starts, depths, strict=True):
            out.write(
                f"1\t{pos}\t.\tA\t<NON_REF>\t.\tPASS\tEND={pos + 8}\tGT:DP:GQ\t0/0:{depth}:90\n"
            )
    input_ms = round(1e3 * (time.process_time() - start), 3)
    start = time.process_time()
    create_active_genome_index(path, db, parallel_workers=1, reuse_existing=False)
    reader = open_reader(db, need=ActiveGenomeIndexNeed.REFERENCE)
    print(
        json.dumps(
            dict(
                blocks=size,
                sqlite_bytes=db.stat().st_size,
                input_cpu_ms=input_ms,
                build_cpu_ms=round(1e3 * (time.process_time() - start), 3),
            )
        ),
        flush=True,
    )

    def expected(pos):
        # This baseline has the generated arrays in hand. It only works on
        # non-overlapping, sorted, constant-width blocks with known GQ.
        i = bisect_right(starts, pos) - 1
        if i < 0 or starts[i] + 8 < pos:
            return "no_record"
        return "called" if depths[i] >= 10 else "low_quality_call"

    for n in (16, 256, 8192):
        rng = random.Random(5683)
        panel = [("1", rng.randint(1, size * 10)) for _ in range(n)]
        baseline, py = measure(lambda: [expected(pos) for _, pos in panel])
        calls, agi = measure(
            lambda: [r["state"] for r in reader.classify_site_calls(panel)]
        )
        assert baseline == calls
        print(
            json.dumps(dict(sites=n, bisect_ms=py, reader_ms=agi, mismatches=0)),
            flush=True,
        )


if __name__ == "__main__":
    for count in (10000, 100000):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp), count)
