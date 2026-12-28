"""Read individual observations from explicitly selected VCF samples."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any, NamedTuple

from .agi_phase import PhaseSources
from .coordinate_build import ContigBounds
from .indexed_vcf import IndexedVCF
from .interval_mask import IntervalMask
from .record_queries import record_group
from .sample_fields import parse_sample
from .site_join import allele_links
from .site_table import Site
from .vcf import parse_record_fields
from .vcf_alleles import validate_alleles


class Selection(NamedTuple):
    name: str
    index: int
    mask: IntervalMask | None
    text_ps: bool | None

    @classmethod
    def select(
        cls,
        indices: dict[str, int],
        sample: str | None,
        mask: IntervalMask | None = None,
        *,
        text_ps: bool | None = False,
    ) -> Selection:
        if sample is None:
            if len(indices) != 1:
                raise ValueError("Select a sample by name from a multi-sample VCF.")
            sample = next(iter(indices))
        if not isinstance(sample, str) or sample not in indices:
            raise ValueError("Requested sample is missing from VCF header.")
        return cls(sample, indices[sample], mask, text_ps)

    def group(
        self,
        bounds: ContigBounds,
        coords: tuple[str, int, int],
        rows: list[dict[str, Any]],
        *,
        missing_contig: bool = False,
    ) -> dict[str, Any]:
        chrom, _, end = coords
        reason = (
            "contig_not_indexed" if missing_contig else bounds.exclusion(chrom, end)
        )
        data = record_group(coords, rows, self.mask, reason=reason, bounds=bounds, sources=PhaseSources(self.text_ps))
        data["sample_name"] = self.name
        return data

    def query_group(
        self,
        bounds: ContigBounds,
        site: Site,
        rows: list[dict[str, Any]],
        *,
        missing_contig: bool = False,
    ) -> dict[str, Any]:
        coords = site.chrom, site.pos, site.end
        data = self.group(bounds, coords, rows, missing_contig=missing_contig)
        if site.alleles is not None:
            for row in data["records"]:
                row["allele_links"] = allele_links(
                    site, row, in_scope=not data.get("reason")
                )
        return data


def observation(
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
        # Repeated nearby point queries otherwise decompress the same BGZF
        # block once per target. HTSlib owns this cache until the reader closes.
        self.reader.add_hts_options([b"cache_size=1048576"])
        self._indices = {name: i for i, name in enumerate(self.samples)}
        self.columns: dict[str, Selection] = {}

    def select(self, label: str, sample: str | None, mask: IntervalMask | None) -> None:
        self.columns[label] = Selection.select(self._indices, sample, mask, text_ps=self.text_ps)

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
                if self.position(contig, fields[1]) is None:
                    continue
                validate_alleles(fields[3], fields[4])
                for label, selection in self.columns.items():
                    row = observation(fields, selection, start, end)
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
        return self.columns[label].group(
            self.bounds, (chrom, start, end), rows, missing_contig=not contigs
        )

    def query(self, site: Site) -> Iterator[tuple[str, dict[str, Any]]]:
        self.check()
        contigs = self.aliases(site.chrom)
        rows: dict[str, list[dict[str, Any]]] = {label: [] for label in self.columns}
        for name in contigs:
            for label, row in self.rows(name, site.pos, site.end):
                rows[label].append(row)
        for label, selection in self.columns.items():
            yield (
                label,
                selection.query_group(
                    self.bounds, site, rows.pop(label), missing_contig=not contigs
                ),
            )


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
