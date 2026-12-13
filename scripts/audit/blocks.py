from genomi.active_genome_index.active_genome_index import (
    create_active_genome_index,
    open_reader,
    ActiveGenomeIndexNeed,
)
from pathlib import Path
import tempfile
import time
import statistics

with tempfile.TemporaryDirectory() as d:
    p = Path(d)
    vc = p / "data.vcf"
    db = p / "agi.sqlite"
    header = Path("tests/data/tiny.gvcf.vcf").read_text().split("1\t10001")[0]
    for group in ["same", "mixed", "missing"]:
        with vc.open("w") as f:
            f.write(header)
            for i in range(20000):
                dp = {
                    "same": 30,
                    "mixed": 30 + i % 5,
                    "missing": "." if i % 50 == 0 else 30,
                }[group]
                f.write(
                    f"1\t{i * 10 + 1}\t.\tA\t<NON_REF>\t.\tPASS\tEND={i * 10 + 10}\tGT:DP:GQ\t0/0:{dp}:40\n"
                )
        t = time.perf_counter()
        create_active_genome_index(vc, db, parallel_workers=1, reuse_existing=False)
        build = time.perf_counter() - t
        reader = open_reader(db, need=ActiveGenomeIndexNeed.REFERENCE)
        times = []
        for i in range(11):
            t = time.perf_counter()
            result = reader.query_region("1", 199801, 200000)
            times.append(time.perf_counter() - t)
        print(
            group,
            round(build, 3),
            db.stat().st_size,
            len(result),
            round(statistics.median(times) * 1000, 3),
        )
