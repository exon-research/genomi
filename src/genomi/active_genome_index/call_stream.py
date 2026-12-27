"""Decode one sample's observations from caller-owned VCF lines or live records."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from itertools import chain
from typing import TYPE_CHECKING, Any

from ..coordinates import chromosome_aliases
from .indexed_vcf import vcf_layout, vcf_position
from .site_table import Site
from .tabix_calls import Selection, observation

if TYPE_CHECKING:
    from pysam import VariantHeader, VariantRecord


def _line(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError(
            "Use VCF text lines or pysam VariantRecord objects, without mixing."
        )
    value = value.removesuffix("\n").removesuffix("\r")
    if "\n" in value or "\r" in value:
        raise ValueError("Expected a single VCF line per item.")
    return value


def _header_lines(header: str | Iterable[str] | VariantHeader) -> list[str]:
    if isinstance(header, str):
        return header.splitlines()
    if isinstance(header, Iterable):
        return [_line(line) for line in header]
    from pysam import VariantHeader

    if not isinstance(header, VariantHeader):
        raise TypeError(
            "Supply VCF header text, header lines or a pysam VariantHeader."
        )
    return str(header).splitlines()


def _live_lines(
    records: Iterable[VariantRecord], header: VariantHeader, text: str, width: int
) -> Iterator[str]:
    from pysam import VariantRecord

    for record in records:
        if not isinstance(record, VariantRecord):
            raise TypeError("Expected pysam VariantRecord objects from one header.")
        if (
            record.header is not header
            or len(header.samples) != width
            or len(record.samples) != width
        ):
            raise ValueError("Use records from one unchanged pysam header.")
        # Capture the current edits before the caller can reuse this object.
        yield str(record)
    if str(header) != text:
        raise ValueError("The pysam header changed during decoding.")


def _stream(
    records: Iterable[str] | Iterable[VariantRecord],
    header: str | Iterable[str] | VariantHeader | None,
) -> tuple[list[str], Iterable[str]]:
    # A caller's iterator can modify a live header even before its first yield.
    supplied = _header_lines(header) if header is not None else None
    source = iter(records.splitlines() if isinstance(records, str) else records)
    try:
        first = next(source)
    except StopIteration:
        if supplied is None:
            raise ValueError(
                "Supply a VCF header including #CHROM for an empty stream."
            )
        return supplied, ()

    if isinstance(first, str):
        if supplied is not None:
            return supplied, chain((first,), source)
        lines = []
        for line in chain((first,), source):
            lines.append(_line(line))
            if not line.startswith("##"):
                break
        return lines, source

    from pysam import VariantRecord

    if not isinstance(first, VariantRecord):
        raise TypeError("Expected VCF text lines or pysam VariantRecord objects.")
    live = first.header
    text = str(live)
    lines = text.splitlines()
    if supplied is not None and supplied != lines:
        raise ValueError("Supplied VCF header differs from the pysam record header.")
    return lines, _live_lines(chain((first,), source), live, text, len(live.samples))


def decode_calls(
    records: Iterable[str] | Iterable[VariantRecord],
    site: Site,
    build: str,
    sample: str | None,
    header: str | Iterable[str] | VariantHeader | None,
) -> dict[str, Any]:
    lines, source = _stream(records, header)
    if (
        not lines
        or not lines[-1].startswith("#CHROM\t")
        or any(not line.startswith("##") for line in lines[:-1])
    ):
        raise ValueError("Supply one VCF header ending in a #CHROM line.")
    _, names, bounds = vcf_layout(lines, build)
    selection = Selection.select({name: i for i, name in enumerate(names)}, sample)
    contigs = chromosome_aliases(site.chrom)
    rows = []
    for raw in source:
        fields = _line(raw).split("\t")
        chrom = fields[0]
        if len(fields) != 9 + len(names) or chrom.startswith("#"):
            raise ValueError("VCF record disagrees with the supplied header.")
        if not chrom or chrom == "." or not chrom.isprintable() or " " in chrom:
            raise ValueError("Expected a placed VCF record with a contig.")
        pos = vcf_position(bounds, chrom, fields[1])
        if chrom not in contigs or pos > site.end:
            continue
        row = observation(fields, selection, site.pos, site.end)
        if row is not None:
            rows.append(row)
    # A mutable supplied header can change even when filtering emits only
    # text or removes every record. Check it after exhausting the source.
    if header is not None and not isinstance(header, (str, Iterable)):
        if str(header).splitlines() != lines:
            raise ValueError("The supplied pysam header changed during decoding.")
    return selection.query_group(bounds, site, rows)
