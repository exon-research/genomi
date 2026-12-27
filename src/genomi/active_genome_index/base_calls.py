"""Single-base, per-source evidence from local indexed VCFs. No quality policy."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from typing import Any

from .observations import called_indices, format_observed_genotype
from .sample_fields import valid_format_key
from .site_table import Site

Fetch = Callable[[str, int, int], str]
_BASES = frozenset("ACGT")
Row = dict[str, Any]


def field_names(fields: Sequence[str]) -> tuple[str, ...]:
    if (
        not isinstance(fields, Sequence)
        or isinstance(fields, (str, bytes))
        or not all(isinstance(name, str) and valid_format_key(name) for name in fields)
        or len(set(fields)) != len(fields)
    ):
        raise ValueError("Supply a sequence of distinct FORMAT field names.")
    return tuple(fields)


def _reference(fetch: Fetch, chrom: str, pos: int, size: int) -> str | None:
    # The caller owns the open reference and its assembly. Use the spelling
    # from the target table, including when the VCF uses a chromosome alias.
    bases = fetch(chrom, pos - 1, pos - 1 + size)
    if not isinstance(bases, str):
        raise ValueError("A reference fetch must return sequence text.")
    bases = bases.upper()
    return bases if len(bases) == size and set(bases) <= _BASES else None


def _resolve(
    site: Site,
    record: Row,
    ref: str | None,
    fasta: str | None,
    fetch: Fetch | None,
) -> tuple[str, list[str]]:
    """Resolve only substitutions with a unique base-to-base correspondence."""
    gt = record["genotype"] or ""
    ids = called_indices(gt, record["alts"])
    if not ids or record["allele_counts"] is None:
        return "no_call", []
    anchor = record["pos"]
    offset = site.pos - anchor
    source = record["ref"].upper()
    if not source or not set(source) <= _BASES:
        return "ambiguous_reference", []
    if fetch is not None:
        # A block can be anchored on a different base. Check both coordinates.
        actual = (
            fasta
            if not offset and len(source) == 1
            else _reference(fetch, site.chrom, anchor, len(source))
        )
        if fasta is None or actual is None:
            return "ambiguous_reference", []
        if actual != source or (ref and ref != fasta):
            return "reference_mismatch", []
    if offset < 0 or site.pos > record["end"]:
        return "outside_record", []
    block = record.get("span_basis") == "vcf_reference_block"
    if offset >= len(source):
        if not block or any(ids):
            return "unresolved_overlap", []
        if fasta is None:
            return "reference_required", []
        return "reference_block", [fasta] * len(ids)
    if ref and ref != source[offset]:
        return "reference_mismatch", []
    bases = []
    for index in ids:
        allele = record["alts"][index - 1].upper() if index else source
        if len(allele) != len(source) or not set(allele) <= _BASES:
            return "unresolved_overlap", []
        bases.append(allele[offset])
    return ("reference_block" if block else "literal"), bases


def _block_extent(record: Row) -> str | None:
    if record.get("span_basis") != "vcf_reference_block":
        return None
    if record["sample"].get("LEN") not in (None, "", "."):
        return "FORMAT/LEN"
    if any(
        part.startswith("END=") and part != "END=."
        for part in record["info_raw"].split(";")
    ):
        return "INFO/END"
    return "REF"


def base_rows(
    number: int,
    site: Site,
    calls: dict[str, Row],
    fetch: Fetch | None,
    fields: tuple[str, ...],
) -> Iterator[Row]:
    """Emit one scalar row per overlap, or one explicit miss per source."""
    ref, alt = (x.upper() for x in site.alleles) if site.alleles else (None, None)
    if site.pos != site.end or (
        site.alleles and (ref not in _BASES or alt not in _BASES or ref == alt)
    ):
        raise ValueError(f"Supply a point or a single SNV at site {number}.")
    fasta = (
        _reference(fetch, site.chrom, site.pos, 1)
        if fetch is not None
        and any(g["records"] and not g.get("reason") for g in calls.values())
        else None
    )
    for label, group in calls.items():
        records = group["records"]
        for ordinal, record in enumerate(records or [{}], 1):
            if reason := group.get("reason") or record.get("reason"):
                status, bases = reason, []
            elif record:
                status, bases = _resolve(site, record, ref, fasta, fetch)
            else:
                status, bases = "no_record", []
            # Even agreeing duplicates are separate evidence. A numerical
            # dosage is unsafe to aggregate until competing rows are reviewed.
            countable = bool(bases and ref and alt and len(records) == 1)
            row = {
                "site_number": number,
                "label": label,
                "sample_name": group["sample_name"],
                "chrom": site.chrom,
                "pos": site.pos or None,
                "ref": ref,
                "alt": alt,
                "fasta_base": fasta,
                "coverage_state": group["coverage_state"],
                "mask_overlap": group.get("mask_overlap"),
                "record_count": len(records),
                "record_number": ordinal if record else None,
                "status": status,
                "bases": format_observed_genotype(record["genotype"], bases)
                if bases
                else None,
                "ref_copies": bases.count(ref) if countable else None,
                "alt_copies": bases.count(alt) if countable else None,
                "other_copies": sum(b not in (ref, alt) for b in bases)
                if countable
                else None,
                "record_chrom": record.get("chrom"),
                "record_pos": record.get("pos"),
                "record_end": record.get("end"),
                "record_ref": record.get("ref"),
                "record_alt": (",".join(record["alts"]) or ".") if record else None,
                "record_id": record.get("id"),
                "record_kind": record.get("record_kind"),
                "span_basis": record.get("span_basis"),
                "record_mask_overlap": record.get("mask_overlap"),
                "block_extent": _block_extent(record),
                "filter": record.get("filter"),
                "qual": record.get("qual"),
                "gt": record.get("genotype"),
            }
            for name in fields:
                row[f"format_{name}"] = record.get("sample", {}).get(name)
            yield row
