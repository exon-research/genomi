from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.active_genome_index.genotype_qc import assess_region_callability_from_agi
from pathlib import Path
import tempfile
import time
import statistics

with tempfile.TemporaryDirectory() as d:
    p = Path(d)
    vc = p / "data.vcf"
    db = p / "agi.sqlite"
    header = Path("tests/data/tiny.gvcf.vcf").read_text().split("1\t10001")[0]
    with vc.open("w") as f:
        f.write(header)
        f.write("1\t100\t.\tA\t<NON_REF>\t.\tPASS\tEND=110\tGT:DP:GQ\t0/0:30:40\n")
        for i in range(100000):
            f.write(f"1\t{i + 111}\t.\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:30:40\n")
    create_active_genome_index(vc, db, parallel_workers=1, reuse_existing=False)
    times = []
    cpus = []
    for i in range(9):
        t = time.perf_counter()
        cpu = time.process_time()
        result = assess_region_callability_from_agi(db, "1:101-109")
        assert (
            result["covered_bases"] == 9
            and result["can_support_negative_or_reference_claim"]
        )
        times.append(time.perf_counter() - t)
        cpus.append(time.process_time() - cpu)
    print(
        db.stat().st_size,
        "first",
        round(times[0] * 1000, 3),
        "warm median",
        round(statistics.median(times[1:]) * 1000, 3),
        "cpu ms",
        round(statistics.median(cpus[1:]) * 1000, 3),
    )
