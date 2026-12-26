"""Read individual observations from one explicitly selected VCF sample."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any

from .indexed_vcf import IndexedVCF
from .interval_mask import IntervalMask
from .record_queries import record_group
from .sample_fields import parse_sample
from .site_join import allele_links
from .site_table import Site
from .vcf import parse_record_fields


class TabixCalls(IndexedVCF):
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
        super().__init__(stack, path, build, allow_older_index=allow_older_index)
        if sample is None:
            if len(self.samples) != 1:
                raise ValueError("Select a sample by name from a multi-sample VCF.")
            sample = self.samples[0]
        if sample not in self.samples:
            raise ValueError("Requested sample is missing from VCF header.")
        self.name = sample
        self.column = self.samples.index(sample)
        self.mask = mask

    def rows(self, contig: str, start: int, end: int) -> Iterator[dict[str, Any]]:
        with closing(self.lines(contig, start, end)) as stream:
            yield from self._decode(stream, contig, start, end)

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
