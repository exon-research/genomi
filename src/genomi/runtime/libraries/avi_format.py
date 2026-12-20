"""On-disk AVI contracts shared by the installer and local queries."""

from __future__ import annotations

import gzip
import math
from pathlib import Path

import pysam

from ...active_genome_index.snv_observations import canonical_nuclear_chrom


def index_path(path: Path) -> Path | None:
    return next((p for ext in (".tbi", ".csi") if (p := Path(str(path) + ext)).is_file()), None)


def parse_scores(line: str) -> tuple[str, int, str, list[tuple[str, float, float]]]:
    """Decode one target row. Grouped VCF INFO arrays follow ALT order, including zeroes."""
    fields = line.rstrip("\r\n").split("\t")
    chrom = canonical_nuclear_chrom(fields[0])
    if len(fields) == 6:
        _, position, ref, alt, raw, phred = fields
    elif len(fields) == 8:
        _, position, _, ref, alt, _, _, info = fields
        annotations = dict(part.split("=", 1) for part in info.split(";") if "=" in part)
        raw, phred = annotations.get("raw", ""), annotations.get("phred", "")
    else:
        raise ValueError("Expected six-column AVI TSV or sites-only AVI VCF")
    pos = int(position)
    ref = ref.upper()
    alts = alt.upper().split(",")
    bases = {"A", "C", "G", "T"}
    if (
        not chrom
        or pos <= 0
        or ref not in bases
        or len(set(alts)) != len(alts)
        or not set(alts) <= bases - {ref}
        or (len(fields) == 6 and len(alts) != 1)
    ):
        raise ValueError("Invalid nuclear AVI SNV")
    scores = []
    for allele, value, rank in zip(alts, raw.split(","), phred.split(","), strict=True):
        score, scaled = float(value), float(rank)
        if not math.isfinite(score) or not math.isfinite(scaled) or scaled < 0:
            raise ValueError("Invalid AVI score")
        scores.append((allele, score, scaled))
    return chrom, pos, ref, scores


def validate(path: Path) -> str:
    with path.open("rb") as stream:
        compressed = stream.read(2) == b"\x1f\x8b"
    opener = gzip.open if compressed else open
    with opener(path, "rt", encoding="ascii") as handle:
        for _ in range(10000):
            line = handle.readline(65537)
            if not line or len(line) > 65536:
                raise ValueError("Expected AVI score records")
            if line.startswith(("##reference=", "##assembly=")) and any(
                build in line.lower() for build in ("grch37", "hg19")
            ):
                raise ValueError("Expected GRCh38 AVI scores")
            if not line.strip() or line.startswith("#") or line.split("\t", 2)[1:2] in (["pos"], ["POS"]):
                continue
            chrom, pos, _, _ = parse_scores(line)
            break
        else:
            raise ValueError("AVI header too long")
    idx = index_path(path)
    if idx:
        with pysam.TabixFile(str(path), index=str(idx)) as tbx:
            contig = line.split("\t", 1)[0]
            if not any(row == line.rstrip("\r\n") for row in tbx.fetch(contig, pos - 1, pos)):
                raise ValueError(f"AVI index mismatch on {chrom}")
    return "vcf" if line.count("\t") == 7 else "tsv"
