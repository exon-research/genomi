"""Pinned public benchmark inputs. No access to an existing Genomi home."""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

# Always extract whole intervals. Use the same nominal ranges on both builds,
# without treating positions on different assemblies as equivalent.
WINDOWS = (
    (1, 55000000, 55500000),
    (1, 169400000, 169600000),
    (6, 25900000, 26200000),
    (9, 22000000, 22200000),
    (10, 94700000, 95100000),
    (10, 112900000, 115000000),
    (19, 44000000, 46000000),
    (22, 42000000, 43000000),
)
FILES = json.loads(Path(__file__).with_name("inputs.json").read_text())


def _verify(path: Path, expected: str) -> None:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != expected:
        raise ValueError(
            f"Unexpected content for {path.name}. Check the upstream release before updating the pin."
        )


def prepare(root: Path, fetch: bool) -> None:
    for name, spec in FILES.items():
        target = root / name
        if not fetch or target.exists():
            _verify(target, spec["sha256"])
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        url = spec["url"]
        urls = [url]
        # NCBI moves dated releases into annual archives.
        if "/clinvar_20261208." in url:
            urls.append(
                url.replace("/clinvar_20261208.", "/archive_2.0/2026/clinvar_20261208.")
            )
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            staging = Path(tmp) / target.name
            for candidate in urls:
                result = subprocess.run(
                    ["curl", "-fsSL", "--retry", "2", "-o", str(staging), candidate]
                )
                if result.returncode == 0:
                    break
            result.check_returncode()
            _verify(staging, spec["sha256"])
            staging.replace(target)


def score_rows(path: Path) -> list[dict[str, str]]:
    with gzip.open(path, "rt") as stream:
        return list(
            csv.DictReader(
                (line for line in stream if not line.startswith("#")), delimiter="\t"
            )
        )


def project(path: Path, prefix: str, output: Path, score: list[dict[str, str]]) -> None:
    regions = set(WINDOWS)
    for row in score:
        chrom, pos = int(row["hm_chr"]), int(row["hm_pos"])
        if not any(c == chrom and a <= pos <= b for c, a, b in regions):
            regions.add((chrom, pos, pos))
    output.parent.mkdir(parents=True, exist_ok=True)
    bed = output.with_suffix(".bed")
    bed.write_text(
        "".join(f"{prefix}{c}\t{a - 1}\t{b}\n" for c, a, b in sorted(regions))
    )
    subprocess.run(
        [
            "bcftools",
            "view",
            "--no-version",
            "-R",
            str(bed),
            "-Oz",
            "-o",
            str(output),
            str(path),
        ],
        check=True,
    )


def query(path: Path, fmt: str):
    text = subprocess.check_output(
        ["bcftools", "query", "-f", fmt + "\\n", str(path)], text=True
    )
    for line in text.splitlines():
        yield line.split("\t")
