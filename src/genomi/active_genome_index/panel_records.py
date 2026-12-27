"""Filter indexed VCF rows before projecting sample fields for genotype matrices."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import closing

import numpy as np

from .indexed_vcf import IndexedVCF
from .panel_positions import windows


_SEQUENCE = re.compile(r"[ACGTNacgtn]+")
_SYMBOLIC = re.compile(r"<[^,<>\s]+>")
# VCF 4.5 section 1.4.7. A mate can name a reference contig or an
# assembly contig in brackets. Colons are legal inside the name too.
_CONTIG = r"(?![*=])[A-Za-z0-9!#$%&*+./:;=?@^_|~-]+"
_MATE = re.compile(rf"([\[\]])(?:{_CONTIG}|<{_CONTIG}>):[0-9]+\1")


def _other_alt(value: str) -> bool:
    """Accept symbolic, spanning deletion, single and paired breakend forms."""
    if value == "*" or _SYMBOLIC.fullmatch(value):
        return True
    if value.startswith(".") or value.endswith("."):
        return bool(
            _SEQUENCE.fullmatch(value[1:] if value.startswith(".") else value[:-1])
        )
    match = _MATE.search(value)
    if match and match.start() == 0:
        return bool(_SEQUENCE.fullmatch(value[match.end() :]))
    if match and match.end() == len(value):
        return bool(_SEQUENCE.fullmatch(value[: match.start()]))
    return False


def projected_row(raw: str, width: int, take: np.ndarray | None) -> list[str]:
    row = raw.split("\t", 9)
    if len(row) != 10 or row[9].count("\t") != width - 1:
        raise ValueError("Indexed VCF record disagrees with sample count.")
    if not _SEQUENCE.fullmatch(row[3]) or (
        row[4] != "."
        and any(
            not _SEQUENCE.fullmatch(a) and not _other_alt(a) for a in row[4].split(",")
        )
    ):
        raise ValueError("Invalid VCF REF or ALT field.")
    if take is not None:
        row[9] = _select_samples(row[9], width, take)
    return row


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
    with closing(region_lines(reader, name, start, stop, sites)) as stream:
        for _, raw in stream:
            yield projected_row(raw, len(reader.samples), take)


def region_lines(
    reader: IndexedVCF,
    name: str,
    start: int,
    stop: int,
    sites: frozenset[int] | None,
) -> Iterator[tuple[int, str]]:
    """Read through POS before parsing alleles or copying sample data."""
    if sites is not None and not sites:
        return
    prefix = name + "\t"
    regions = ((start, stop),) if sites is None else windows(sites)
    for left, right in regions:
        with closing(reader.lines(name, left, right)) as stream:
            for raw in stream:
                limit = raw.find("\t", len(prefix))
                if limit < 0 or not raw.startswith(prefix):
                    raise ValueError(
                        "Expected a placed VCF record on the selected contig."
                    )
                pos = reader.position(name, raw[len(prefix) : limit])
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
