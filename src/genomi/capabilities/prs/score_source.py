"""Parse a scoring file and identify all of its uncompressed bytes, including skipped rows."""

from __future__ import annotations

import csv
import gzip
import hashlib
import math
from pathlib import Path
from typing import Any

from . import accounting, pgs_catalog
from .score_builds import normalize_build

JsonObject = dict[str, Any]
_MODEL_FLAGS = {"is_haplotype", "is_diplotype", "is_interaction", "is_dominant", "is_recessive"}
_DOSAGE_WEIGHTS = {"dosage_0_weight", "dosage_1_weight", "dosage_2_weight"}


def parse_scoring_file(path: str | Path) -> JsonObject:
    metadata: JsonObject = {}
    variants: list[JsonObject] = []
    skipped: dict[str, int] = {}
    header: list[str] | None = None
    names: list[str] = []
    delimiter = "\t"
    digest = hashlib.sha256()
    for line_number, raw_line in enumerate(_iter_text_lines(path), start=1):
        digest.update(raw_line.encode("utf-8"))
        line = raw_line.rstrip("\n\r")
        if not line:
            continue
        if line.startswith("#"):
            _parse_metadata_line(line, metadata)
            continue
        if header is None:
            delimiter = "\t" if "\t" in line else " "
            header = _split_line(line, delimiter)
            names = [name.strip().lower() for name in header]
            if len(set(names)) != len(names):
                raise ValueError(f"Duplicate scoring file column on line {line_number}.")
            model_columns = {
                i: name for i, name in enumerate(names) if name in _MODEL_FLAGS | _DOSAGE_WEIGHTS
            }
            continue
        row_values = _split_line(line, delimiter)
        if row_values == header or (
            any(v.strip().lower() in {"effect_allele", "effect allele"} for v in row_values)
            and any(v.strip().lower() in {"effect_weight", "weight", "beta"} for v in row_values)
        ):
            raise ValueError(f"Repeated scoring file header on line {line_number}.")
        if not header or len(row_values) < len(header):
            skipped["malformed_row"] = skipped.get("malformed_row", 0) + 1
            continue
        for i, name in model_columns.items():
            value = row_values[i].strip().lower()
            if value in {"", ".", "na", "nr"} or (name in _MODEL_FLAGS and value in {"false", "0"}):
                continue
            raise ValueError(f"Unsupported non-additive score field {name} on line {line_number}")
        row = dict(zip(names, row_values, strict=False))
        parsed = _variant_from_row(row, line_number=line_number)
        if parsed.get("status") != "usable":
            reason = str(parsed.get("reason") or "unusable")
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        variants.append({"variant_index": len(variants), **parsed["variant"]})
    if header is None:
        raise ValueError(f"scoring file has no header row: {path}")
    accounting.source_term_count(len(variants), skipped, metadata)
    return {
        "pgs_id": pgs_catalog.normalize_pgs_id(metadata.get("pgs_id")),
        "metadata": metadata,
        "scoring_file_sha256": digest.hexdigest(),
        "columns": header,
        "variants": variants,
        "variant_count": len(variants),
        "skipped": skipped,
        "harmonized": {"hm_chr", "hm_pos"} <= set(names),
    }


def _variant_from_row(row: JsonObject, *, line_number: int) -> JsonObject:
    harmonized = "hm_chr" in row or "hm_pos" in row
    if harmonized:
        chrom, pos = _first_value(row, "hm_chr"), _first_value(row, "hm_pos")
        if not chrom or not pos:
            return {"status": "skipped", "reason": "incomplete_harmonized_coordinates"}
    else:
        chrom = _first_value(row, "chr_name", "chromosome", "chrom", "chr")
        pos = _first_value(row, "chr_position", "position", "pos")
    effect_allele = _unambiguous(row, ("effect_allele", "effect allele"), line_number)
    other_allele = _unambiguous(row, ("other_allele", "non_effect_allele"), line_number)
    if not other_allele:
        other_allele = _first_value(row, "reference_allele", "hm_inferOtherAllele")
    weight = _unambiguous(row, ("effect_weight", "weight", "beta"), line_number, numeric=True)
    if not chrom or not pos or not effect_allele or not weight:
        return {"status": "skipped", "reason": "missing_required_columns"}
    try:
        parsed_pos = int(str(pos).replace(",", ""))
        parsed_weight = float(str(weight))
    except ValueError:
        return {"status": "skipped", "reason": "invalid_position_or_weight"}
    if parsed_pos < 1 or not _normalize_chrom(chrom):
        return {"status": "skipped", "reason": "invalid_coordinates"}
    if not math.isfinite(parsed_weight):
        raise ValueError(f"Non-finite effect weight on line {line_number}")
    effect = _clean_allele(effect_allele)
    other = _clean_allele(other_allele)
    if not _is_supported_allele(effect) or (other and not _is_supported_allele(other)):
        return {"status": "skipped", "reason": "unsupported_allele"}
    rsid = _first_value(row, "hm_rsid", "rsid", "rs_id")
    variant_id = _first_value(row, "hm_variant_id", "variant_id", "variantID") or rsid or f"{chrom}:{parsed_pos}:{effect}:{other}"
    return {
        "status": "usable",
        "variant": {
            "variant_id": str(variant_id),
            "rsid": str(rsid or ""),
            "chrom": _normalize_chrom(str(chrom)),
            "pos": parsed_pos,
            "effect_allele": effect,
            "other_allele": other or None,
            "effect_weight": parsed_weight or 0.0,
            "harmonized": harmonized,
            "palindromic": _is_palindromic(effect, other),
            "source_row_number": line_number,
        },
    }


def _iter_text_lines(path: str | Path):
    source = Path(path)
    opener = gzip.open if source.name.endswith(".gz") else open
    with opener(source, "rt", encoding="utf-8", newline="") as handle:
        yield from handle


def _split_line(line: str, delimiter: str) -> list[str]:
    if delimiter == "\t":
        return next(csv.reader([line], delimiter="\t"))
    return line.split()


def _parse_metadata_line(line: str, metadata: JsonObject) -> None:
    clean = line.lstrip("#").strip()
    if not clean or clean.startswith("#"):
        return
    if "=" in clean:
        key, value = clean.split("=", 1)
    elif ":" in clean:
        key, value = clean.split(":", 1)
    else:
        return
    key = key.strip().strip("#").strip().replace(" ", "_").lower()
    if key == "polygenic_score_(pgs)_id":
        key = "pgs_id"
    if key:
        if key == "pgs_id" and key in metadata:
            if pgs_catalog.normalize_pgs_id(metadata[key]) != pgs_catalog.normalize_pgs_id(value):
                raise ValueError("Conflicting scoring file declarations for pgs_id.")
        if key == "variants_number" and key in metadata and metadata[key] != value.strip():
            raise ValueError("Conflicting scoring file declarations for variants_number.")
        if key in {"genome_build", "hmpos_build"} and key in metadata:
            if normalize_build(metadata[key]) != normalize_build(value):
                raise ValueError(f"Conflicting scoring file declarations for {key}.")
        metadata[key] = value.strip()


def _unambiguous(row: JsonObject, names: tuple[str, ...], line: int, *, numeric: bool = False) -> str:
    values = [
        value for key in names
        if (value := row.get(key, "").strip()).upper() not in {"", "NA", "NR", "."}
    ]
    if len(values) > 1:
        equal = len(set(map(str.upper, values))) == 1
        if numeric and not equal:
            try:
                equal = len(set(map(float, values))) == 1
            except ValueError:
                pass
        if not equal:
            raise ValueError(f"Conflicting {names[0]} fields on line {line}.")
    return values[0] if values else ""


def _first_value(row: JsonObject, *names: str) -> str:
    for name in names:
        value = row.get(name.lower())
        if value not in (None, "", "NR", "NA"):
            return str(value).strip()
    return ""


def _clean_allele(value: object) -> str:
    return str(value or "").strip().upper()


def _is_supported_allele(value: str) -> bool:
    if not value or value in {".", "?", "NR"}:
        return False
    if any(char in value for char in "<>[]"):
        return False
    return all(base in {"A", "C", "G", "T", "I", "D"} for base in value)


def _is_palindromic(effect: str, other: str) -> bool:
    if len(effect) != 1 or len(other) != 1:
        return False
    return {effect, other} in ({"A", "T"}, {"C", "G"})


def _normalize_chrom(value: str) -> str:
    clean = value.strip()
    if clean.lower().startswith("chr"):
        return clean[3:]
    return clean
