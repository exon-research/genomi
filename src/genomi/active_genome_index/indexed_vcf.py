"""Validate a local indexed VCF once and share its cursors across sample readers."""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator
from contextlib import ExitStack
from pathlib import Path

from ..coordinates import chromosome_aliases
from ..runtime.static_dependencies import (
    infer_genome_build_from_metadata,
    vcf_attributes,
)
from .coordinate_build import ContigBounds, check_table_build, require_agi_build
from .phase_sets import ps_declaration


MAX_POS = 2**31 - 1
# Amortize the worker and block buffers over enough compressed data.
_STREAM_THRESHOLD = 1 << 20
FormatDeclarations = dict[str, tuple[str, str] | None]


def _version(path: Path) -> tuple[int, ...]:
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _samples(header: list[str], *, sites_only: bool = False) -> tuple[str, ...]:
    columns = [line.split("\t") for line in header if line.startswith("#CHROM\t")]
    if sites_only:
        if columns != [["#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO"]]:
            raise ValueError("Expected a sites-only VCF with eight columns.")
        return ()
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
    if (
        not samples
        or any(not name.strip() for name in samples)
        or len(samples) != len(set(samples))
    ):
        raise ValueError("A VCF requires unique, nonempty sample names.")
    return tuple(samples)


def format_declarations(header: Iterable[str]) -> FormatDeclarations:
    """Keep Number and Type per source. Only consumers of a field require its declaration."""
    fields: FormatDeclarations = {}
    for line in header:
        if not line.startswith("##FORMAT=<"):
            continue
        pairs, complete = vcf_attributes(
            line.removeprefix("##FORMAT=<").removesuffix(">")
        )
        attrs = dict(pairs)
        valid = complete and line.endswith(">") and len(pairs) == len(attrs)
        for key, name in pairs:
            if key == "ID":
                fields[name] = (
                    (attrs.get("Number", ""), attrs.get("Type", ""))
                    if valid and name not in fields
                    else None
                )
    return fields


def vcf_layout(
    header: list[str], build: str, *, sites_only: bool = False
) -> tuple[str | None, tuple[str, ...], ContigBounds]:
    """Apply the same sample and coordinate checks to indexed files and live records."""
    inferred = infer_genome_build_from_metadata(header)
    require_agi_build(inferred, build)
    declared = check_table_build(header, build)
    return inferred or declared, _samples(header, sites_only=sites_only), ContigBounds(header, build)


def vcf_position(bounds: ContigBounds, contig: str, field: str) -> int:
    """Check the actual record start against the index, assembly and declared bounds."""
    # Tabix can parse zero-padded POS as octal, assigning a different locus.
    if len(field) > 1 and field.startswith("0"):
        raise ValueError("VCF POS must be decimal without leading zeroes.")
    if (
        not field.isascii()
        or not field.isdecimal()
        or not 1 <= (pos := int(field)) <= MAX_POS
    ):
        raise ValueError("Expected a placed VCF record on the selected contig.")
    if reason := bounds.exclusion(contig, pos):
        raise ValueError(f"VCF POS exceeds contig bounds ({reason}).")
    return pos


class IndexedPair:
    """Pin a local data file and its unique index for the reader's lifetime."""

    def __init__(self, path: Path, allow_older_index: bool, *, kind: str = "BGZF VCF"):
        if not isinstance(allow_older_index, bool):
            raise ValueError("allow_older_index must be boolean.")
        self.path = path.expanduser().absolute()
        candidates = [Path(str(self.path) + suffix) for suffix in (".tbi", ".csi")]
        indexes = [p for p in candidates if p.is_file()]
        if not self.path.is_file() or len(indexes) != 1:
            raise ValueError(
                f"Supply a local {kind} with one adjacent .tbi or .csi index."
            )
        self.index = indexes[0]
        self.version, self.index_version = _version(self.path), _version(self.index)
        if self.index_version[3] < self.version[3] and not allow_older_index:
            raise ValueError(
                "Index is older than its VCF. Rebuild it or verify the pair independently "
                "before setting allow_older_index=True."
            )

    def check(self) -> None:
        if (
            _version(self.path) != self.version
            or _version(self.index) != self.index_version
        ):
            raise ValueError("The VCF or index changed. Reopen a consistent pair.")


class IndexedVCF(IndexedPair):
    """File pairing, assembly, sample metadata and indexed region access."""

    def __init__(
        self,
        stack: ExitStack,
        path: Path,
        build: str,
        *,
        allow_older_index: bool,
        sites_only: bool = False,
    ):
        import pysam

        super().__init__(path, allow_older_index)
        self.reader = stack.enter_context(
            pysam.TabixFile(
                os.fspath(self.path), index=os.fspath(self.index), encoding="utf-8"
            )
        )
        header = list(self.reader.header)
        self.header_build, self.samples, self.bounds = vcf_layout(header, build, sites_only=sites_only)
        self.format_declarations = format_declarations(header)
        self.text_ps = ps_declaration(self.format_declarations.get("PS", ("1", "Integer")))
        self.width = 8 if sites_only else 9 + len(self.samples)
        self.contigs = frozenset(self.reader.contigs)
        self._scanning = False
        self.check()

    def position(self, contig: str, field: str) -> int | None:
        # Tabix can return a telomeric POS 0 for the first reference base.
        # That sentinel is outside every one-based query.
        return None if field == "0" else vcf_position(self.bounds, contig, field)

    def _whole(self, contig: str) -> Iterator[str]:
        """Sequential BGZF scan for a whole single-contig file."""
        from io import BufferedReader

        from isal import igzip_threaded

        prefix = contig.encode("utf-8") + b"\t"
        # Keep the read buffer as wide as the inflater's blocks so a long
        # line does not cause repeated small transfers from its worker.
        chunk = 1 << 20
        compressed = igzip_threaded.open(self.path, "rb", threads=1, block_size=chunk)
        with BufferedReader(compressed.detach(), buffer_size=chunk) as stream:
            self.check()
            for line in stream:
                if line.startswith(b"#"):
                    continue
                if not line.startswith(prefix):
                    raise ValueError("VCF record disagrees with the single indexed contig.")
                yield line.rstrip(b"\r\n").decode("utf-8")

    def lines(self, contig: str, start: int, end: int) -> Iterator[str]:
        if (
            start == 1
            and end == MAX_POS
            and len(self.contigs) == 1
            and contig in self.contigs
            and self.version[2] >= _STREAM_THRESHOLD
        ):
            yield from self._whole(contig)
            return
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
