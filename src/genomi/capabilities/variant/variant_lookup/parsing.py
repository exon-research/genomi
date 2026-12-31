from __future__ import annotations

import json
import re
from typing import Any

from ....active_genome_index.observations import normalize_allele
from ....active_genome_index.vcf import parse_region
from ....coordinates import is_rsid
from ....runtime.liftover import build_spellings

JsonObject = dict[str, Any]

RSID_RE = re.compile(r"\brs[1-9][0-9]*\b", re.IGNORECASE)
# Scan candidates first. Matching only valid tokens would drop a malformed
# second selector. The words "rsID" and "rsIDs" introduce identifiers in prose.
_RSID_TOKEN = re.compile(r"\brs(?!ids?\b)[+-]?\w+\b", re.IGNORECASE)
_COORDINATE_START = re.compile(r"\b(?:chr[\w.]+|[0-9]{1,2}|X|Y|M|MT):(?=\S|$)", re.IGNORECASE)
# A comma belongs to a position only inside a group of three digits.
# Use the same grammar at both ends of an interval and for single loci.
_POSITION = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
_CHROM = r"\b(?:chr)?(?P<chrom>[1-9][0-9]?|X|Y|M|MT):"
_COORDINATE = _CHROM + rf"(?P<pos>{_POSITION})\b"
# A spaced lowercase word followed by more text can start a prose clause
# ("a variant", "can you"). Compact lists and single bases stay selectors.
_MORE_ALT = r"\s*,(?!\s+(?-i:a|[a-z]{2,})\s+\w)\s*[ACGTN]+\b"
_ALTERNATES = rf"(?P<alt>[ACGTN]+\b(?:{_MORE_ALT})*)"
EXACT_COLON_RE = re.compile(_COORDINATE + r":(?P<ref>[ACGTN]+):" + _ALTERNATES, re.IGNORECASE)
EXACT_ARROW_RE = re.compile(_COORDINATE + r"\s+(?P<ref>[ACGTN]+)\s*(?:>|/)\s*" + _ALTERNATES, re.IGNORECASE)
REGION_RE = re.compile(_CHROM + rf"(?P<start>{_POSITION})-(?P<end>{_POSITION})\b", re.IGNORECASE)
_REGION_PARAMETER = re.compile(rf"[^\s,:]+:{_POSITION}(?:-{_POSITION})?")
LOCUS_RE = re.compile(_COORDINATE, re.IGNORECASE)
_COMMA = re.compile(r"\s*,(?P<space>\s*)")
_UNSUPPORTED_TOKEN = re.compile(
    r"$|[,.]|[0-9]+(?=:|\s*$)|(?:[A-Z]+|[a-z])\b(?=\s*(?:$|[,?!.]))|(?i:x|del|ins|dup|inv)\b"
)
_ALLELE_SYMBOL = re.compile(r"\s*[:<>/\[\]*+Δ-]")
_UNSUPPORTED_FILTER = re.compile(
    r"\s*(?::(?=\S)|\.[0-9]|(?:REF|ALT)\s*[=:]|[ACGTN]+\s*[:>/]|(?-i:[ACGTN]+\s+[ACGTN]+\b))",
    re.IGNORECASE,
)


_BREAKEND = r"(?P<bracket>[\[\]])[^\s,\[\]:]+:[1-9][0-9]*(?P=bracket)"


def _valid_alternate(alt: str) -> bool:
    if re.fullmatch(r"[ACGTN]+|\*|<[^\s,<>]+>|\.[ACGTN]+|[ACGTN]+\.", alt):
        return True
    return bool(
        re.fullmatch(r"[ACGTN]+" + _BREAKEND, alt) or re.fullmatch(_BREAKEND + r"[ACGTN]+", alt)
    )


class UnsupportedSelector(ValueError):
    """An explicit selector cannot be represented by the requested lookup."""


def _allele_targets(chrom: str, pos: int, ref: str, alt: str, genome_build: str, *, source: str) -> list[JsonObject]:
    ref = _clean_allele(ref)
    alternates = [_clean_allele(value) for value in alt.split(",")]
    if not re.fullmatch("[ACGTN]+", ref) or not all(map(_valid_alternate, alternates)) or ref in alternates:
        raise UnsupportedSelector("Supply distinct REF and ALT alleles at the same position.")
    return [_allele_target(chrom, pos, ref, value, genome_build, source=source) for value in alternates]


def _bounded_limit(limit: int) -> int:
    return max(1, min(int(limit or 20), 200))


def _resolve_targets(
    *,
    query: str | None,
    rsid: str | None,
    chrom: str | None,
    pos: int | str | None,
    ref: str | None,
    alt: str | None,
    region: str | None,
    genome_build: str,
    warnings: list[str],
) -> list[JsonObject]:
    targets: list[JsonObject] = []
    if rsid is not None:
        targets.append({"target_type": "rsid", "rsid": _normalize_rsid(rsid), "resolution_status": "identifier"})

    cleaned_chrom = _clean_chrom(chrom) if chrom else None
    if any(value is not None for value in (chrom, pos, ref, alt)):
        if not cleaned_chrom or pos is None:
            raise UnsupportedSelector("Supply the chromosome and a positive position together.")
        parsed_pos = _position(pos)
        if ref is not None or alt is not None:
            if not ref or not alt:
                raise UnsupportedSelector("Supply both REF and ALT to select an allele.")
            targets.extend(_allele_targets(cleaned_chrom, parsed_pos, ref, alt, genome_build, source="parameters"))
        else:
            targets.append(_locus_target(cleaned_chrom, parsed_pos, genome_build, source="parameters"))

    if region is not None:
        region = region.strip()
        try:
            if not _REGION_PARAMETER.fullmatch(region):
                raise ValueError("Invalid region syntax")
            reg_chrom, start, end = parse_region(region)
        except ValueError as exc:
            if targets or query or ":" in region:
                raise UnsupportedSelector("Supply a complete region with ordered coordinates.") from exc
            warnings.append("invalid_region_input:target_not_resolved")
        else:
            targets.append(_region_target(_clean_chrom(reg_chrom), start, _position(end), genome_build, source="parameters"))

    if query:
        for match in _RSID_TOKEN.finditer(query):
            _check_selector_end(query, match.end(), identifier=True)
            targets.append({"target_type": "rsid", "rsid": _normalize_rsid(match.group(0)), "resolution_status": "identifier"})
        targets.extend(_coordinate_targets(query, genome_build))

    targets = _dedupe_targets(targets)
    if not targets:
        warnings.append("no_variant_target_resolved:provide_rsid_allele_locus_or_region")
    return targets


def _check_selector_end(query: str, end: int, *, identifier: bool = False) -> None:
    if _UNSUPPORTED_FILTER.match(query, end) or (not identifier and _ALLELE_SYMBOL.match(query, end)):
        raise UnsupportedSelector("Supply a complete allele, locus or region.")
    comma = _COMMA.match(query, end)
    if not comma or LOCUS_RE.match(query, comma.end()) or RSID_RE.match(query, comma.end()):
        return
    # A comma may introduce a prose clause, but a broken list or an
    # additional allele selector cannot be treated as punctuation.
    if not comma["space"] or any(
        pattern.match(query, comma.end()) for pattern in (_UNSUPPORTED_TOKEN, _ALLELE_SYMBOL, _UNSUPPORTED_FILTER)
    ):
        raise UnsupportedSelector("Supply complete positions, rsIDs or ALT sequences after a comma.")


def _coordinate_targets(query: str, genome_build: str) -> list[JsonObject]:
    targets = []
    cursor = 0
    while token := _COORDINATE_START.search(query, cursor):
        locus = LOCUS_RE.match(query, token.start())
        if not locus:
            raise UnsupportedSelector("Supply a complete chromosome and position.")
        chrom = _clean_chrom(locus["chrom"])
        position = _position(locus["pos"])
        exact = EXACT_COLON_RE.match(query, locus.start()) or EXACT_ARROW_RE.match(query, locus.start())
        interval = REGION_RE.match(query, locus.start())
        cursor = (exact or interval or locus).end()
        _check_selector_end(query, cursor)
        if exact:
            targets.extend(_allele_targets(chrom, position, exact["ref"], exact["alt"], genome_build, source="query_text"))
            continue
        if interval:
            end = _position(interval["end"])
            if end < position:
                raise UnsupportedSelector("The region end must be at or after its start.")
            targets.append(_region_target(chrom, position, end, genome_build, source="query_text"))
            continue
        targets.append(_locus_target(chrom, position, genome_build, source="query_text"))
    return targets


def _inferred_allele_targets(public_context: JsonObject, *, genome_build: str) -> list[JsonObject]:
    """Resolve rsID ClinVar hits into Active Genome Index lookup targets.

    The Active Genome Index only carries an rsID in its `rsid` column when the
    source VCF populated the ID field; most whole-genome VCFs leave it empty, so
    a direct `rsid = ?` lookup misses. ClinVar's rsID→coordinate table closes
    that gap. For each resolved rsID we emit two targets:

      * an exact-allele target (chrom/pos/ref/alt) for a precise sample match, and
      * a locus target (chrom/pos) so the sample's genotype at that position is
        reported even when the stored ALT differs from ClinVar's representation
        or the call is homozygous-reference — i.e. rsID → coordinate → observed
        sample genotype, not only rsID → exact ALT.

    Coordinates are already constrained to the lookup's genome build upstream
    (`_query_clinvar_rsid` filters on `cr.genome_build`), so the inferred targets
    match the Active Genome Index build.
    """

    targets: list[JsonObject] = []
    seen_loci: set[tuple[str, int, str]] = set()
    for row in public_context.get("clinvar_by_rsid", []):
        if not (row.get("chrom") and row.get("pos")):
            continue
        chrom = _clean_chrom(row["chrom"])
        pos = int(row["pos"])
        build = str(row.get("genome_build") or genome_build)
        inferred_from = {"rsid": row.get("rsid"), "source": "clinvar_variant_rsids"}
        if row.get("ref") and row.get("alt"):
            allele = _allele_target(
                chrom,
                pos,
                _clean_allele(row["ref"]),
                _clean_allele(row["alt"]),
                build,
                source="clinvar_rsid",
            )
            allele["inferred_from"] = inferred_from
            targets.append(allele)
        locus_key = (build, pos, chrom)
        if locus_key not in seen_loci:
            seen_loci.add(locus_key)
            locus = _locus_target(chrom, pos, build, source="clinvar_rsid")
            locus["inferred_from"] = inferred_from
            targets.append(locus)
    return targets


def _allele_target(chrom: str, pos: int, ref: str, alt: str, genome_build: str, *, source: str) -> JsonObject:
    return {
        "target_type": "allele",
        "chrom": chrom,
        "pos": pos,
        "ref": ref,
        "alt": alt,
        "genome_build": genome_build,
        "resolution_status": "complete_allele",
        "source": source,
    }


def _locus_target(chrom: str, pos: int, genome_build: str, *, source: str) -> JsonObject:
    return {
        "target_type": "locus",
        "chrom": chrom,
        "pos": pos,
        "genome_build": genome_build,
        "resolution_status": "locus_only",
        "source": source,
    }


def _region_target(chrom: str, start: int, end: int, genome_build: str, *, source: str) -> JsonObject:
    return {
        "target_type": "region",
        "chrom": chrom,
        "start": start,
        "end": end,
        "genome_build": genome_build,
        "resolution_status": "region",
        "source": source,
    }


def _target_key(target: JsonObject) -> str:
    target_type = str(target.get("target_type"))
    if target_type == "rsid":
        return f"rsid:{target.get('rsid')}"
    if target_type == "allele":
        return f"allele:{target.get('genome_build')}:{target.get('chrom')}-{target.get('pos')}-{target.get('ref')}-{target.get('alt')}"
    if target_type == "locus":
        return f"locus:{target.get('genome_build')}:{target.get('chrom')}:{target.get('pos')}"
    if target_type == "region":
        return f"region:{target.get('genome_build')}:{target.get('chrom')}:{target.get('start')}-{target.get('end')}"
    return json.dumps(target, sort_keys=True)


def _dedupe_targets(targets: list[JsonObject]) -> list[JsonObject]:
    seen: set[str] = set()
    deduped: list[JsonObject] = []
    for target in targets:
        key = _target_key(target)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(target)
    return deduped


def _dedupe_records(records: list[JsonObject], keys: tuple[str, ...]) -> list[JsonObject]:
    seen: set[str] = set()
    deduped: list[JsonObject] = []
    for record in records:
        key_parts: list[str] = []
        for key in keys:
            value = record.get(key)
            if isinstance(value, dict):
                value = json.dumps(value, sort_keys=True)
            key_parts.append(str(value))
        composite = "\x1f".join(key_parts)
        if composite in seen:
            continue
        seen.add(composite)
        deduped.append(record)
    return deduped


def _dedupe_scalar(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _normalize_rsid(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip().lower()
    if not is_rsid(cleaned):
        raise UnsupportedSelector("Supply one rsID or use query for multiple targets.")
    return cleaned


def _clean_chrom(value: Any) -> str:
    text = str(value).strip()
    if text.lower().startswith("chr"):
        text = text[3:]
    return text.upper() if text.upper() in {"X", "Y", "M", "MT"} else text


def _chrom_aliases(chrom: str) -> list[str]:
    cleaned = _clean_chrom(chrom)
    aliases = [cleaned]
    chr_alias = "chr" + cleaned
    if chr_alias not in aliases:
        aliases.append(chr_alias)
    if cleaned == "MT":
        aliases.extend(["M", "chrM"])
    elif cleaned == "M":
        aliases.extend(["MT", "chrMT"])
    return list(dict.fromkeys(aliases))


def _clean_allele(value: Any) -> str:
    return normalize_allele(str(value).strip())


def _position(value: str | int) -> int:
    position = _int_or_none(value)
    if position is None or not 1 <= position < 2**63:
        raise UnsupportedSelector("Supply a positive position within the signed 64-bit range.")
    return position


def _int_or_none(value: Any) -> int | None:
    if value is None or not re.fullmatch(_POSITION, str(value).strip()):
        return None
    try:
        return int(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _effective_genome_build(genome_build: str | None) -> str:
    value = str(genome_build or "").strip()
    if value and value.lower() != "auto":
        return build_spellings(value)[0]
    return "GRCh38"
