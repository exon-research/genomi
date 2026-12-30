"""Parse a scoring file and identify all of its uncompressed bytes, including skipped rows."""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import math
import re
from collections import deque
from pathlib import Path
from typing import Any

from ...coordinates import chromosome_key
from . import accounting, pgs_catalog
from .score_builds import normalize_build

JsonObject = dict[str, Any]
_MODEL_FLAGS = {"is_haplotype", "is_diplotype", "is_interaction", "is_dominant", "is_recessive"}
_DOSAGE_WEIGHTS = {"dosage_0_weight", "dosage_1_weight", "dosage_2_weight"}
_RATIO = r"(?:or|hr|rr|odds ratio|hazard ratio|risk ratio|relative risk)"
_RAW_RATIOS = re.compile(rf"(?:(?:adjusted|raw|unadjusted) )?{_RATIO}(?: {_RATIO})*(?: per (?:effect )?allele)?")
_NON_ADDITIVE = re.compile(
    r"\b(?:multiplicative|product|expected risk|non ?additive|dominant|recessive|haplotype|diplotype|interaction)\b"
)
_MODEL_COLUMNS = _MODEL_FLAGS | _DOSAGE_WEIGHTS | {"weight_type", "inclusion_criteria"}
_COEFFICIENT = re.compile(r"[+-]?([0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")


class UnsupportedScoreFormula(ValueError):
    def __init__(self, weight_type: str):
        self.details = {"reason": "unsupported_score_formula", "weight_type": weight_type}
        super().__init__(f"Unsupported score formula for weight_type={weight_type!r}.")


def validate_weight_type(value: object) -> None:
    """Reject declared products and raw ratios. Log ratios are per-copy coefficients."""
    if value is None:
        return
    weight_type = str(value).strip()
    normalized = re.sub(r"[^a-z0-9]+", " ", weight_type.casefold()).strip()
    if _NON_ADDITIVE.search(normalized) or _RAW_RATIOS.fullmatch(normalized):
        raise UnsupportedScoreFormula(weight_type)


# Only content digests and term counts are shared. Paths and term data are never cached here.
# Reads still verify every byte of both the original and the SQLite snapshot.
_VALIDATED: deque[bytes] = deque(maxlen=128)


def _interpretation_key(sha256: str, count: int, skipped: dict, metadata: dict, harmonized: bool) -> bytes:
    fields = [sha256, count, skipped, metadata, harmonized]
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).digest()


def parse_scoring_file(path: str | Path) -> JsonObject:
    variants: list[JsonObject] = []
    return {**_parse(path, variants), "variants": variants}


def catalog_table_issue(
    source_kind: str, declared_count: object, *, harmonized: bool, count: int, skipped: dict[str, int],
) -> str | None:
    """Check the selected Catalog file against the complete table before scoring."""
    if source_kind not in {"pgs_catalog_harmonized_positions", "pgs_catalog_original_scoring_file"}:
        return None
    if harmonized != (source_kind == "pgs_catalog_harmonized_positions"):
        return "catalog_coordinate_basis_mismatch"
    if declared_count is not None and str(declared_count).strip() != str(count + sum(skipped.values())):
        return "catalog_variant_count_mismatch"
    return None


def valid_interpretation(path: Path, manifest: JsonObject) -> bool:
    """A retained file must pass the same input checks as a fresh import."""
    key = _interpretation_key(
        manifest["scoring_file_sha256"], manifest["variant_count"], manifest["skipped"],
        manifest["scoring_file_metadata"], manifest["coordinate_basis"] == "harmonized_pair",
    )
    if key in _VALIDATED:
        return True
    parsed = _parse(path, None)
    return key == _interpretation_key(
        parsed["scoring_file_sha256"], parsed["variant_count"], parsed["skipped"],
        parsed["metadata"], parsed["harmonized"],
    )


def _parse(path: str | Path, variants: list[JsonObject] | None) -> JsonObject:
    metadata: JsonObject = {}
    count = 0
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
            model_columns = {i: name for i, name in enumerate(names) if name in _MODEL_COLUMNS}
            continue
        row_values = _split_line(line, delimiter)
        if len(row_values) > len(header):
            raise ValueError(f"Unexpected extra scoring fields on line {line_number}.")
        if row_values == header or (
            any(v.strip().lower() in {"effect_allele", "effect allele"} for v in row_values)
            and any(v.strip().lower() in {"effect_weight", "weight", "beta"} for v in row_values)
        ):
            raise ValueError(f"Repeated scoring file header on line {line_number}.")
        if not header or len(row_values) < len(header):
            skipped["malformed_row"] = skipped.get("malformed_row", 0) + 1
            continue
        for i, name in model_columns.items():
            if name == "weight_type":
                validate_weight_type(row_values[i])
                continue
            value = row_values[i].strip().lower()
            if value in {"", ".", "na", "nr"} or (name in _MODEL_FLAGS and value in {"false", "0"}):
                continue
            raise ValueError(f"Unsupported non-additive score field {name} on line {line_number}")
        row = dict(zip(names, row_values, strict=True))
        parsed = _variant_from_row(row, line_number=line_number)
        if parsed.get("status") != "usable":
            reason = str(parsed.get("reason") or "unusable")
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        if variants is not None:
            variants.append({"variant_index": count, **parsed["variant"]})
        count += 1
    if header is None:
        raise ValueError(f"scoring file has no header row: {path}")
    accounting.source_term_count(count, skipped, metadata)
    harmonized = {"hm_chr", "hm_pos"} <= set(names)
    _VALIDATED.append(_interpretation_key(digest.hexdigest(), count, skipped, metadata, harmonized))
    return {
        "pgs_id": pgs_catalog.normalize_pgs_id(metadata.get("pgs_id")),
        "metadata": metadata,
        "scoring_file_sha256": digest.hexdigest(),
        "columns": header,
        "variant_count": count,
        "skipped": skipped,
        "harmonized": harmonized,
    }


def _variant_from_row(row: JsonObject, *, line_number: int) -> JsonObject:
    harmonized = "hm_chr" in row or "hm_pos" in row
    chrom, pos = _coordinates(row, harmonized, line_number)
    if harmonized and (not chrom or not pos):
        return {"status": "skipped", "reason": "incomplete_harmonized_coordinates"}
    effect_allele = _unambiguous(row, ("effect_allele", "effect allele"), line_number)
    other_allele = _unambiguous(row, ("other_allele", "non_effect_allele", "reference_allele"), line_number)
    if not other_allele:
        other_allele = _first_value(row, "hm_inferOtherAllele")
    weight = _unambiguous(row, ("effect_weight", "weight", "beta"), line_number, numeric=True)
    if not chrom or not pos or not effect_allele or not weight:
        return {"status": "skipped", "reason": "missing_required_columns"}
    try:
        parsed_pos = int(pos.replace(",", ""))
        parsed_weight = float(str(weight))
    except ValueError:
        return {"status": "skipped", "reason": "invalid_position_or_weight"}
    if not 1 <= parsed_pos <= 2**63 - 1:
        return {"status": "skipped", "reason": "invalid_coordinates"}
    if not math.isfinite(parsed_weight):
        raise ValueError(f"Non-finite effect weight on line {line_number}")
    effect = _clean_allele(effect_allele)
    other = _clean_allele(other_allele)
    if effect == other and _is_supported_allele(effect):
        raise ValueError(f"Identical effect and other alleles on line {line_number}.")
    if not _is_supported_allele(effect) or (other and not _is_supported_allele(other)):
        return {"status": "skipped", "reason": "unsupported_allele"}
    rsid = _first_value(row, "hm_rsid", "rsid", "rs_id")
    variant_id = _first_value(row, "hm_variant_id", "variant_id", "variantID") or rsid or f"{chrom}:{parsed_pos}:{effect}:{other}"
    return {
        "status": "usable",
        "variant": {
            "variant_id": str(variant_id),
            "rsid": str(rsid or ""),
            "chrom": chrom,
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
        try:
            return next(csv.reader([line], delimiter="\t", strict=True))
        except csv.Error as exc:
            raise ValueError("Malformed quoted scoring field.") from exc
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
    key = "_".join(key.strip().strip("#").lower().split())
    key = {
        "polygenic_score_(pgs)_id": "pgs_id",
        "original_genome_build": "genome_build",
        "number_of_variants": "variants_number",
    }.get(key, key)
    if key:
        if key == "weight_type":
            validate_weight_type(value)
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
    if numeric:
        for value in values:
            token = _COEFFICIENT.fullmatch(value)
            if not token or (float(value) == 0 and token[1].strip("0.")):
                raise ValueError(f"Invalid or underflowing {names[0]} on line {line}.")
    if len(values) > 1:
        equal = len(set(map(str.upper, values))) == 1
        if numeric and not equal:
            equal = len(set(map(float, values))) == 1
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


_POSITION = re.compile(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)")


def _coordinates(row: JsonObject, harmonized: bool, line: int) -> tuple[str, str]:
    """Resolve declarations in one assembly. Reported coordinates can differ from harmonized ones."""
    chrom = ""
    for name in (("hm_chr",) if harmonized else ("chr_name", "chromosome", "chrom", "chr")):
        value = _first_value(row, name)
        if not value:
            continue
        bare = value[3:] if value[:3].lower() == "chr" else value
        if not bare or bare[:3].lower() == "chr" or any(s.isspace() for s in bare):
            raise ValueError(f"Invalid chromosome on line {line}.")
        if chrom and chromosome_key(chrom) != chromosome_key(bare):
            raise ValueError(f"Conflicting chromosome fields on line {line}.")
        chrom = chrom or bare
    pos = ""
    for name in (("hm_pos",) if harmonized else ("chr_position", "position", "pos")):
        value = _first_value(row, name)
        if not value:
            continue
        if not _POSITION.fullmatch(value):
            raise ValueError(f"Malformed position on line {line}.")
        if pos and pos.replace(",", "").lstrip("0") != value.replace(",", "").lstrip("0"):
            raise ValueError(f"Conflicting position fields on line {line}.")
        pos = value
    return chrom, pos
