"""Read explicitly supplied, indexed VCFs without a registry, session or implicit sample."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from ..coordinates import chromosome_aliases
from ..runtime.static_dependencies import (
    contig_attributes,
    infer_genome_build_from_metadata,
)
from .coordinate_build import check_table_build, require_agi_build
from .interval_mask import IntervalMask
from .record_queries import record_group
from .sample_fields import parse_sample
from .site_join import allele_links
from .site_table import Site
from .vcf import parse_record_fields


def _version(path: Path) -> tuple[int, ...]:
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _sample(header: list[str], name: str | None) -> tuple[str, int, int]:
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
    if name is None:
        if len(samples) != 1:
            raise ValueError("Select a sample by name from a multi-sample VCF.")
        name = samples[0]
    if name not in samples:
        raise ValueError("Requested sample is missing from VCF header.")
    return name, samples.index(name), len(columns[0])


class TabixCalls:
    """Bind one sample column to a local VCF and its companion tabix or CSI index."""

    def __init__(
        self,
        stack: ExitStack,
        path: Path,
        build: str,
        sample: str | None,
        mask: IntervalMask | None,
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
            pysam.TabixFile(os.fspath(self.path), index=os.fspath(self.index))
        )
        header = list(self.reader.header)
        self.header_build = infer_genome_build_from_metadata(header)
        require_agi_build(self.header_build, build)
        check_table_build(header, build)
        self.name, self.column, self.width = _sample(header, sample)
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
        self.mask = mask
        self._scanning = False
        self.check()

    def check(self) -> None:
        if (
            _version(self.path) != self.version
            or _version(self.index) != self.index_version
        ):
            raise ValueError("The VCF or index changed. Reopen a consistent pair.")

    def rows(self, contig: str, start: int, end: int) -> Iterator[dict[str, Any]]:
        # A nested scan or point lookup needs its own cursor. A lone scan
        # should not reopen and parse the same index for every chromosome.
        nested = self._scanning
        stream = self.reader.fetch(contig, start - 1, end, multiple_iterators=nested)
        if not nested:
            self._scanning = True
        try:
            yield from self._decode(stream, contig, start, end)
        finally:
            if not nested:
                self._scanning = False

    def _decode(
        self, stream: Iterator[str], contig: str, start: int, end: int
    ) -> Iterator[dict[str, Any]]:
        for raw in stream:
            fields = raw.split("\t")
            if len(fields) != self.width or fields[0] != contig:
                raise ValueError(
                    "Indexed VCF record disagrees with the selected contig or header."
                )
            rec = parse_record_fields(
                fields, sample_name=self.name, sample_index=self.column
            )
            if rec.pos < 1 or not rec.ref or rec.ref == "." or not rec.alt:
                raise ValueError(
                    "Expected placed VCF observations with REF and ALT fields."
                )
            sample = parse_sample(rec.format, rec.sample)
            gt = sample.get("GT")
            stop, kind, _ = rec.observed_span(gt, include_literal_ref=True)
            if stop < start or rec.pos > end:
                continue
            yield {
                "chrom": rec.chrom,
                "pos": rec.pos,
                "end": stop,
                "id": rec.record_id if rec.record_id != "." else None,
                "ref": rec.ref,
                "alt": rec.alt,
                "alts": rec.alts,
                "qual": rec.qual if rec.qual != "." else None,
                "filter": rec.filter,
                "record_kind": kind,
                "genotype": gt,
                "sample": sample,
                "info_raw": rec.info,
                "format": rec.format.split(":"),
            }

    def aliases(self, chrom: str) -> list[str]:
        return [name for name in chromosome_aliases(chrom) if name in self.contigs]

    def group(
        self,
        chrom: str,
        start: int,
        end: int,
        rows: list[dict[str, Any]],
        contigs: list[str],
    ) -> dict[str, Any]:
        data = record_group((chrom, start, end), rows, self.mask)
        data["sample_name"] = self.name
        if not contigs:
            data.update(
                coverage_state="out_of_scope_for_input", reason="contig_not_indexed"
            )
        elif all(self.lengths.get(name, end) < end for name in contigs):
            data["reason"] = "outside_declared_contig"
            if not rows:
                data["coverage_state"] = "out_of_scope_for_input"
        return data

    def query(self, site: Site) -> dict[str, Any]:
        self.check()
        contigs = self.aliases(site.chrom)
        rows = [row for name in contigs for row in self.rows(name, site.pos, site.end)]
        self.check()
        data = self.group(site.chrom, site.pos, site.end, rows, contigs)
        if site.ref:
            for row in data["records"]:
                row["allele_links"] = allele_links(site, row)
        return data
