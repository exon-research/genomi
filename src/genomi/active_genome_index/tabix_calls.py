"""Read individual observations from explicitly selected VCF samples."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any, NamedTuple

from ..runtime.static_dependencies import outside_primary_contig
from .indexed_vcf import IndexedVCF
from .interval_mask import IntervalMask
from .record_queries import record_group
from .sample_fields import parse_sample
from .site_join import allele_links
from .site_table import Site
from .vcf import parse_record_fields


class Selection(NamedTuple):
    name: str
    index: int
    mask: IntervalMask | None


def _observation(
    fields: list[str], selection: Selection, start: int, end: int
) -> dict[str, Any] | None:
    # A mixed record can span different intervals in different samples.
    rec = parse_record_fields(
        fields, sample_name=selection.name, sample_index=selection.index
    )
    if rec.pos < 1 or not rec.ref or rec.ref == "." or not rec.alt:
        raise ValueError("Expected placed VCF observations with REF and ALT fields.")
    if not rec.format or not rec.sample:
        raise ValueError(
            "Expected nonempty VCF FORMAT and selected sample fields. Use '.' for missing data."
        )
    sample = parse_sample(rec.format, rec.sample)
    gt = sample.get("GT")
    stop, kind, _ = rec.observed_span(gt, include_literal_ref=True)
    if stop < start or rec.pos > end:
        return None
    return {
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


class TabixCalls(IndexedVCF):
    """Bind independent sample selections to a single indexed VCF."""

    def __init__(
        self,
        stack: ExitStack,
        path: Path,
        build: str,
        *,
        allow_older_index: bool,
    ):
        super().__init__(stack, path, build, allow_older_index=allow_older_index)
        self._build = build
        self._indices = {name: i for i, name in enumerate(self.samples)}
        self.columns: dict[str, Selection] = {}

    def select(self, label: str, sample: str | None, mask: IntervalMask | None) -> None:
        if sample is None:
            if len(self.samples) != 1:
                raise ValueError("Select a sample by name from a multi-sample VCF.")
            sample = self.samples[0]
        if sample not in self._indices:
            raise ValueError("Requested sample is missing from VCF header.")
        self.columns[label] = Selection(sample, self._indices[sample], mask)

    def rows(
        self, contig: str, start: int, end: int
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        with closing(self.lines(contig, start, end)) as stream:
            for raw in stream:
                fields = raw.split("\t")
                if len(fields) != self.width or fields[0] != contig:
                    raise ValueError(
                        "Indexed VCF record disagrees with the selected contig or header."
                    )
                for label, selection in self.columns.items():
                    row = _observation(fields, selection, start, end)
                    if row is not None:
                        yield label, row

    def group(
        self,
        label: str,
        chrom: str,
        start: int,
        end: int,
        rows: list[dict[str, Any]],
        contigs: list[str],
    ) -> dict[str, Any]:
        selection = self.columns[label]
        data = record_group((chrom, start, end), rows, selection.mask)
        data["sample_name"] = selection.name
        if not contigs:
            data.update(
                coverage_state="out_of_scope_for_input", reason="contig_not_indexed"
            )
        elif all(self.lengths.get(name, end) < end for name in contigs):
            data["reason"] = "outside_declared_contig"
        elif outside_primary_contig(chrom, end, self._build):
            data["reason"] = "outside_assembly_contig"
        if "reason" in data and not rows:
            data["coverage_state"] = "out_of_scope_for_input"
        return data

    def query(self, site: Site) -> Iterator[tuple[str, dict[str, Any]]]:
        self.check()
        contigs = self.aliases(site.chrom)
        rows: dict[str, list[dict[str, Any]]] = {label: [] for label in self.columns}
        for name in contigs:
            for label, row in self.rows(name, site.pos, site.end):
                rows[label].append(row)
        for label in self.columns:
            data = self.group(
                label, site.chrom, site.pos, site.end, rows.pop(label), contigs
            )
            if site.ref:
                for row in data["records"]:
                    row["allele_links"] = allele_links(site, row)
            yield label, data


def query_calls(
    readers: dict[str, TabixCalls], site: Site
) -> dict[str, dict[str, Any]]:
    """Fetch once per path and contig, then restore the requested label order."""
    sources = dict.fromkeys(readers.values())
    groups = {}
    for reader in sources:
        groups.update(reader.query(site))
    for reader in sources:
        reader.check()
    return {label: groups[label] for label in readers}
