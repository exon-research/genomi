"""Validate a local indexed VCF once and share its cursors across sample readers."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path

from ..coordinates import chromosome_aliases
from ..runtime.static_dependencies import (
    contig_attributes,
    infer_genome_build_from_metadata,
)
from .coordinate_build import check_table_build, require_agi_build


def _version(path: Path) -> tuple[int, ...]:
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _samples(header: list[str]) -> tuple[str, ...]:
    columns = [line.split("\t") for line in header if line.startswith("#CHROM\t")]
    if len(columns) != 1 or columns[0][:9] != [
        "#CHROM",
        "POS",
        "ID",
        "REF",
        "ALT",
        "QUAL",
        "FILTER",
        "INFO",
        "FORMAT",
    ]:
        raise ValueError("Expected a VCF with FORMAT and one or more samples.")
    samples = columns[0][9:]
    if not samples or not all(samples) or len(samples) != len(set(samples)):
        raise ValueError("A VCF requires unique, nonempty sample names.")
    return tuple(samples)


class IndexedVCF:
    """File pairing, assembly, sample metadata and indexed region access."""

    def __init__(
        self,
        stack: ExitStack,
        path: Path,
        build: str,
        *,
        allow_older_index: bool,
    ):
        import pysam

        self.path = path.expanduser().absolute()
        candidates = [Path(str(self.path) + suffix) for suffix in (".tbi", ".csi")]
        indexes = [p for p in candidates if p.is_file()]
        if not self.path.is_file() or len(indexes) != 1:
            raise ValueError(
                "Supply a local BGZF VCF with one adjacent .tbi or .csi index."
            )
        self.index = indexes[0]
        self.version, self.index_version = _version(self.path), _version(self.index)
        if self.index_version[3] < self.version[3] and not allow_older_index:
            raise ValueError(
                "Index is older than its VCF. Rebuild it or verify the pair independently "
                "before setting allow_older_index=True."
            )
        self.reader = stack.enter_context(
            pysam.TabixFile(
                os.fspath(self.path), index=os.fspath(self.index), encoding="utf-8"
            )
        )
        header = list(self.reader.header)
        self.header_build = infer_genome_build_from_metadata(header)
        require_agi_build(self.header_build, build)
        declared = check_table_build(header, build)
        self.header_build = self.header_build or declared
        self.samples = _samples(header)
        self.width = 9 + len(self.samples)
        self.contigs = frozenset(self.reader.contigs)
        self.lengths: dict[str, int] = {}
        for line in header:
            if line.startswith("##contig=<"):
                attrs = contig_attributes(line)
                name, length = attrs.get("ID"), attrs.get("length")
                if name and length:
                    if (
                        not length.isdecimal()
                        or int(length) < 1
                        or self.lengths.get(name, int(length)) != int(length)
                    ):
                        raise ValueError("Invalid or conflicting VCF contig lengths.")
                    self.lengths[name] = int(length)
        self._scanning = False
        self.check()

    def check(self) -> None:
        if (
            _version(self.path) != self.version
            or _version(self.index) != self.index_version
        ):
            raise ValueError("The VCF or index changed. Reopen a consistent pair.")

    def lines(self, contig: str, start: int, end: int) -> Iterator[str]:
        # A nested scan or point lookup needs its own cursor. A lone scan
        # should not reopen and parse the same index for every chromosome.
        nested = self._scanning
        stream = self.reader.fetch(contig, start - 1, end, multiple_iterators=nested)
        if not nested:
            self._scanning = True
        try:
            yield from stream
        finally:
            if not nested:
                self._scanning = False

    def aliases(self, chrom: str) -> list[str]:
        return [name for name in chromosome_aliases(chrom) if name in self.contigs]
