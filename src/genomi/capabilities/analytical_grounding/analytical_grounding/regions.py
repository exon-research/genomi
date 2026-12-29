from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ....active_genome_index.coordinate_build import check_table_build
from ....runtime.parameters.evidence import REGION_OVERLAP
from ....runtime.static_dependencies import primary_contig_length
from .helpers import (
    _ccre_class,
    _clean_chrom,
    _clean_text,
    _open_text,
    _overlap_bp,
    _parse_gtf_attributes,
    _same_chrom,
)


@dataclass
class _Track:
    """Results become evidence only after the entire file was read successfully."""

    features: list[dict[str, Any]] = field(default_factory=list)
    tss_records: list[dict[str, Any]] = field(default_factory=list)
    below_threshold: int = 0

    def accept_overlap(self, overlap: int) -> bool:
        if not overlap:
            return False
        if overlap >= REGION_OVERLAP.value():
            return True
        self.below_threshold += 1
        return False


def _track_rows(
    path: Path, chrom: str, assembly: str, *, bed: bool,
) -> Iterator[tuple[list[str], int, int]]:
    """Validate source intervals and convert BED coordinates to one-based closed spans."""
    contig = None
    length = None
    selected = False
    with _open_text(path) as handle:
        for line in handle:
            if not line.strip():
                continue
            if line.startswith("#") or (bed and line.startswith(("track ", "browser "))):
                if not bed and line.startswith("##description:"):
                    line = "##reference=" + line.partition(":")[2]
                check_table_build([line.strip()], assembly)
                continue
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) < 3 or (not bed and len(parts) != 9):
                raise ValueError("Invalid annotation columns.")
            if parts[0] != contig:
                contig = parts[0]
                if _clean_chrom(contig) in {"", "."} or " " in contig:
                    raise ValueError("Invalid annotation chromosome.")
                length = primary_contig_length(_clean_chrom(contig).upper(), assembly)
                selected = _same_chrom(contig, chrom)
            if not bed and (parts[2] in {"", "."} or parts[6] not in {"+", "-", "."} or not parts[8].strip()):
                raise ValueError("Invalid GTF feature.")
            left, right = parts[1:3] if bed else parts[3:5]
            if not (left.isascii() and left.isdecimal() and right.isascii() and right.isdecimal()):
                raise ValueError("Invalid annotation coordinates.")
            start, end = int(left), int(right)
            if bed:
                start += 1
            if start < 1 or end < start or (length is not None and end > length):
                raise ValueError("Invalid annotation interval.")
            if selected:
                yield parts, start, end
    if contig is None:
        raise ValueError("No annotation records.")


def _read_gencode_gtf(path: Path, chrom: str, start: int, end: int, assembly: str) -> _Track:
    track = _Track()
    for parts, rec_start, rec_end in _track_rows(path, chrom, assembly, bed=False):
        rec_chrom, source, feature_type, _, _, _, strand, _, attrs = parts
        overlap = _overlap_bp(start, end, rec_start, rec_end)
        qualifies = track.accept_overlap(overlap)
        if not qualifies and feature_type != "gene":
            continue
        attr_map = _parse_gtf_attributes(attrs)
        gene_symbol = attr_map.get("gene_name") or attr_map.get("gene") or ""
        feature_id = (
            attr_map.get("transcript_id") or attr_map.get("gene_id") or attr_map.get("exon_id")
            or f"{rec_chrom}:{rec_start}-{rec_end}"
        )
        if feature_type == "gene":
            if strand not in {"+", "-"} or not attr_map:
                raise ValueError("Invalid GTF gene.")
            track.tss_records.append({
                "feature_id": feature_id,
                "gene_symbol": gene_symbol,
                "tss": rec_start if strand != "-" else rec_end,
                "source": source or "GENCODE",
            })
        if not qualifies:
            continue
        track.features.append({
            "feature_type": feature_type,
            "feature_id": feature_id,
            "gene_symbol": gene_symbol,
            "overlap_bp": overlap,
            "source": "GENCODE",
            "source_detail": source,
            "chrom": _clean_chrom(rec_chrom),
            "start": rec_start,
            "end": rec_end,
            "strand": strand,
            "attributes": {
                key: value
                for key, value in attr_map.items()
                if key in {"gene_id", "gene_name", "gene_type", "transcript_id", "transcript_type"}
            },
        })
    return track


def _read_encode_ccre_bed(path: Path, chrom: str, start: int, end: int, assembly: str) -> _Track:
    track = _Track()
    for parts, rec_start, rec_end in _track_rows(path, chrom, assembly, bed=True):
        overlap = _overlap_bp(start, end, rec_start, rec_end)
        if not track.accept_overlap(overlap):
            continue
        feature_id = _clean_text(parts[3]) if len(parts) > 3 else f"{parts[0]}:{rec_start}-{rec_end}"
        track.features.append({
            "feature_type": _ccre_class(parts),
            "feature_id": feature_id,
            "overlap_bp": overlap,
            "source": "ENCODE cCRE",
            "chrom": _clean_chrom(parts[0]),
            "start": rec_start,
            "end": rec_end,
        })
    return track
