"""Decode one sample's observations from caller-owned VCF lines or live records."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from functools import lru_cache
from itertools import chain
from numbers import Integral
from typing import TYPE_CHECKING, Any, NamedTuple

from ..coordinates import chromosome_aliases
from ..tables import _cell
from .coordinate_build import ContigBounds
from .indexed_vcf import vcf_layout, vcf_position
from .phase_sets import text_phase_sets
from .site_table import Columns, Site, check_site_build
from .tabix_calls import Selection, observation
from .vcf_alleles import validate_alleles

if TYPE_CHECKING:
    from pysam import VariantHeader, VariantRecord


@lru_cache(maxsize=16)
def _query_columns(header: tuple[str, ...], build: str) -> Columns:
    # Only static field names and the normalized build are shared.
    columns = Columns.parse(header, None, build)
    check_site_build([], build, columns.names)
    return columns


def query_site(
    chrom: str | int,
    pos: int,
    end: int | None,
    ref: str | None,
    alt: str | None,
    build: str,
) -> Site:
    if isinstance(chrom, bool) or not isinstance(chrom, (str, Integral)):
        raise ValueError("Supply a contig name or integer chromosome.")
    target: dict[str, Any] = {"chrom": chrom, "pos": pos}
    if end is not None:
        target["end"] = end
    if ref is not None or alt is not None:
        if not ref or not alt:
            raise ValueError("Supply both genomic REF and ALT.")
        target.update(ref=ref, alt=alt)
    cells = [_cell(value) for value in target.values()]
    if cells[0].startswith("#"):
        raise ValueError("The first site field cannot start with a comment marker.")
    site = _query_columns(tuple(target), build).site(cells, 2)
    if not site.pos:
        raise ValueError("Supply a chromosome and positive position.")
    return site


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
    supplied: list[str] | None,
) -> tuple[list[str], Iterable[str], bool]:
    """Return header, data lines and whether the data came from live records."""
    source = iter(records.splitlines() if isinstance(records, str) else records)
    try:
        first = next(source)
    except StopIteration:
        if supplied is None:
            raise ValueError(
                "Supply a VCF header including #CHROM for an empty stream."
            )
        return supplied, (), False

    if isinstance(first, str):
        if supplied is not None:
            return supplied, chain((first,), source), False
        lines = []
        for line in chain((first,), source):
            lines.append(_line(line))
            if not line.startswith("##"):
                break
        return lines, source, False

    from pysam import VariantRecord

    if not isinstance(first, VariantRecord):
        raise TypeError("Expected VCF text lines or pysam VariantRecord objects.")
    live = first.header
    text = str(live)
    lines = text.splitlines()
    if supplied is not None and supplied != lines:
        raise ValueError("Supplied VCF header differs from the pysam record header.")
    rows = _live_lines(chain((first,), source), live, text, len(live.samples))
    return lines, rows, True


class _Layout(NamedTuple):
    width: int
    bounds: ContigBounds
    selection: Selection
    dummy_ps: bool

    def selection_for(self, *, live: bool) -> Selection:
        # HTSlib inserts this exact declaration for an undeclared PS during
        # parsing. A live header cannot distinguish it from a real declaration.
        if live and self.dummy_ps:
            return self.selection._replace(text_ps=None)
        return self.selection


def _layout(lines: list[str], build: str, sample: str | None) -> _Layout:
    if (
        not lines
        or not lines[-1].startswith("#CHROM\t")
        or any(not line.startswith("##") for line in lines[:-1])
    ):
        raise ValueError("Supply one VCF header ending in a #CHROM line.")
    _, names, bounds = vcf_layout(lines, build)
    selection = Selection.select(
        {name: i for i, name in enumerate(names)}, sample, text_ps=text_phase_sets(lines)
    )
    dummy_ps = '##FORMAT=<ID=PS,Number=1,Type=String,Description="Dummy">' in lines
    return _Layout(9 + len(names), bounds, selection, dummy_ps)


def _group(
    source: Iterable[str], site: Site, layout: _Layout, *, live: bool
) -> dict[str, Any]:
    width, bounds = layout.width, layout.bounds
    selection = layout.selection_for(live=live)
    contigs = chromosome_aliases(site.chrom)
    rows = []
    for raw in source:
        fields = _line(raw).split("\t")
        chrom = fields[0]
        if len(fields) != width or chrom.startswith("#"):
            raise ValueError("VCF record disagrees with the supplied header.")
        if not chrom or chrom == "." or not chrom.isprintable() or " " in chrom:
            raise ValueError("Expected a placed VCF record with a contig.")
        if fields[1] == "0":
            continue
        pos = vcf_position(bounds, chrom, fields[1])
        if chrom not in contigs or pos > site.end:
            continue
        validate_alleles(fields[3], fields[4])
        row = observation(fields, selection, site.pos, site.end)
        if row is not None:
            rows.append(row)
    return selection.query_group(bounds, site, rows)


def _check_header(header: VariantHeader | None, lines: list[str]) -> None:
    if header is not None and str(header).splitlines() != lines:
        raise ValueError("The supplied pysam header changed during decoding.")


def decode_calls(
    records: Iterable[str] | Iterable[VariantRecord],
    site: Site,
    build: str,
    sample: str | None,
    header: str | Iterable[str] | VariantHeader | None,
) -> dict[str, Any]:
    if header is None:
        lines, source, live = _stream(records, None)
        layout = _layout(lines, build, sample)
    else:
        # Reject a bad header or sample before consuming a one-shot source.
        lines = _header_lines(header)
        layout = _layout(lines, build, sample)
        _, source, live = _stream(records, lines)
    supplied_live = None if isinstance(header, (str, Iterable)) else header
    group = _group(source, site, layout, live=live or supplied_live is not None)
    _check_header(supplied_live, lines)
    return group


class CallDecoder:
    """Reuse the layout of one VCF header without holding on to any records."""

    def __init__(
        self,
        header: str | Iterable[str] | VariantHeader,
        build: str,
        sample: str | None,
    ) -> None:
        self._lines = _header_lines(header)
        self._live = None if isinstance(header, (str, Iterable)) else header
        self._layout = _layout(self._lines, build, sample)
        self._build = build

    def __call__(
        self,
        records: Iterable[str] | Iterable[VariantRecord],
        chrom: str | int,
        pos: int,
        end: int | None = None,
        *,
        ref: str | None = None,
        alt: str | None = None,
    ) -> dict[str, Any]:
        """Decode the supplied data rows for one one-based inclusive window."""
        site = query_site(chrom, pos, end, ref, alt, self._build)
        _check_header(self._live, self._lines)
        _, source, live = _stream(records, self._lines)
        group = _group(source, site, self._layout, live=live or self._live is not None)
        _check_header(self._live, self._lines)
        return group
