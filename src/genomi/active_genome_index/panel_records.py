"""Select and validate VCF rows and sample columns for genotype matrices."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Set
from contextlib import closing

import numpy as np

from .coordinate_build import ContigBounds
from .indexed_vcf import IndexedVCF, vcf_position
from .panel_positions import windows
from .vcf_alleles import validate_alleles


try:
    from ._panel_fields import tab_count as _tab_count
except ImportError:
    _tab_count = None


def _width(text: str) -> int:
    if _tab_count is not None and (tabs := _tab_count(text)) is not None:
        return 1 + tabs
    return 1 + text.count("\t")


def sample_selection(samples: Iterable[str] | None) -> tuple[str, ...] | None:
    """Copy an ordered selection once, also for a header view or NumPy array."""
    if samples is None:
        return None
    if isinstance(samples, (str, bytes, Mapping, Set)):
        raise ValueError("Supply an ordered sequence of unique sample names.")
    try:
        chosen = tuple(samples)
    except TypeError as exc:
        raise ValueError("Supply an ordered sequence of unique sample names.") from exc
    if (
        not chosen
        or not all(isinstance(x, str) and x for x in chosen)
        or len(set(chosen)) != len(chosen)
    ):
        raise ValueError("Supply an ordered sequence of unique sample names.")
    return chosen


def selected_columns(
    available: tuple[str, ...], selection: tuple[str, ...] | None
) -> tuple[int, ...] | None:
    if selection is None or selection == available:
        return None
    by_name = {x: i for i, x in enumerate(available)}
    if any(x not in by_name for x in selection):
        raise ValueError("Requested sample is missing from VCF header.")
    return tuple(by_name[x] for x in selection)


def projected_row(
    raw: str,
    width: int,
    take: np.ndarray | None,
    bounds: ContigBounds,
    pos: int | None = None,
) -> list[str]:
    row = raw.split("\t", 9)
    if len(row) != 10 or _width(row[9]) != width:
        raise ValueError("VCF record disagrees with sample count.")
    validate_alleles(row[3], row[4])
    # Indexed cursors already checked POS before selecting this row. Live
    # records reach this point directly. Validate the literal REF only.
    # Insertion length and symbolic event endpoints describe different spans.
    if pos is None:
        pos = vcf_position(bounds, row[0], row[1])
    if len(row[3]) > 1 and (reason := bounds.span_exclusion(row[0], pos, pos, row[3])):
        raise ValueError(f"VCF REF span exceeds contig bounds ({reason}).")
    if take is not None:
        row[9] = _select_samples(row[9], width, take)
    return row


def scan_regions(
    start: int, stop: int, sites: frozenset[int] | None
) -> tuple[tuple[int, int], ...]:
    """Materialize one shared set of windows and release the sorted positions."""
    if sites is None:
        return ((start, stop),)
    return tuple(windows(sites)) if sites else ()


def region_records(
    reader: IndexedVCF,
    name: str,
    start: int,
    stop: int,
    columns: tuple[int, ...] | None,
    sites: frozenset[int] | None,
) -> Iterator[list[str]]:
    """Project sample columns only on selected records."""
    take = np.asarray(columns, dtype=np.intp) if columns is not None else None
    regions = scan_regions(start, stop, sites)
    with closing(region_lines(reader, name, regions, sites)) as stream:
        for pos, raw in stream:
            yield projected_row(raw, len(reader.samples), take, reader.bounds, pos)


def region_lines(
    reader: IndexedVCF,
    name: str,
    regions: tuple[tuple[int, int], ...],
    sites: frozenset[int] | None,
) -> Iterator[tuple[int, str]]:
    """Read through POS before parsing alleles or copying sample data."""
    prefix = name + "\t"
    for left, right in regions:
        with closing(reader.lines(name, left, right)) as stream:
            for raw in stream:
                limit = raw.find("\t", len(prefix))
                if limit < 0 or not raw.startswith(prefix):
                    raise ValueError(
                        "Expected a placed VCF record on the selected contig."
                    )
                field = raw[len(prefix) : limit]
                pos = reader.position(name, field)
                if pos is None:
                    continue
                # Tabix can return an upstream variant in multiple windows.
                if left <= pos <= right and (sites is None or pos in sites):
                    yield pos, raw


def _select_samples(values: str, width: int, columns: np.ndarray) -> str:
    """Project equally sized fields as bytes, preserving the exact sample text."""
    stride, extra = divmod(len(values) + 1, width)
    # The caller counted all tabs. Check their positions too, so a short
    # field next to a longer one cannot shift a sample into another column.
    if (
        not extra
        and values.isascii()
        and values[stride - 1 :: stride].count("\t") == width - 1
    ):
        cells = np.frombuffer((values + "\t").encode("ascii"), dtype=f"V{stride}")
        return cells[columns].tobytes()[:-1].decode("ascii")
    fields = values.split("\t")
    return "\t".join(fields[c] for c in columns)
