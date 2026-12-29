"""Make the same local observations in several explicitly named VCFs at once."""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, closing, contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self
from weakref import WeakSet

from .active_genome_index.allele_sweep import sweep
from .active_genome_index.base_calls import Fetch, base_rows, field_names
from .active_genome_index.call_stream import CallDecoder, decode_calls, query_site
from .active_genome_index.coordinate_build import ContigBounds
from .active_genome_index.interval_mask import IntervalMask, read_mask
from .active_genome_index.site_table import Columns, Site, SiteTable, check_site_build
from .active_genome_index.tabix_calls import TabixCalls, query_calls
from .coordinates import chromosome_key
from .runtime.liftover import normalize_build
from .tables import File, SiteRows, _site_rows

if TYPE_CHECKING:
    from pysam import VariantHeader, VariantRecord

__all__ = ["Callsets"]


def _check_empty_scan(readers: dict[str, TabixCalls]) -> None:
    # An empty index has no per-contig scan to verify the open file pairs.
    for reader in dict.fromkeys(readers.values()):
        reader.check()


def _mapped_sites(
    rows: SiteRows,
    mapping: dict[str, str] | None,
    build: str,
    samples: tuple[ContigBounds, ...],
) -> Iterator[tuple[tuple[str, ...], Site]]:
    lines = _site_rows(rows, mapping, allow_empty=True)
    header = next(lines, None)
    if header is None:
        return
    columns = Columns.parse(tuple(header), mapping, build)
    check_site_build([], build, columns.names)
    for site in columns.joined_sites(enumerate(lines, 2), samples):
        yield columns.header, site


def _file_sites(
    path: Path, mapping: dict[str, str] | None, build: str, samples: tuple[ContigBounds, ...],
) -> Iterator[tuple[tuple[str, ...], Site]]:
    table = SiteTable(path.expanduser(), build, mapping)
    with closing(table.rows(samples)) as stream:
        for site in stream:
            yield table.columns.header, site


class Callsets:
    """Inspect VCF records or compare named local indexed VCFs with optional BED masks.

    with Callsets({"a": "a.vcf.gz", "b": "b.vcf.gz"}, genome_build="GRCh38",
                  beds={"a": "a.bed", "b": "b.bed"}) as panel:
        calls = panel.query("1", 100, ref="A", alt="C")
        for record in calls["a"]["records"]:
            print(record["sample"], record["allele_counts"], record["allele_links"])

    base_calls() produces flat SNV and gVCF rows for DataFrames.
    match_alleles() streams exact intersections with indexed sites-only VCFs.
    iter_alleles() scans without a target list. join_sites() takes a table
    or Python iterable. query() returns overlapping observations by label.
    Callsets.decode() takes VCF lines or pysam records directly for one sample.

    Pass samples={"label": "column"} for multi-sample files. Labels sharing a
    VCF path share one indexed read per region and contig. Use GenotypePanel
    for rectangular genotype arrays. Supply only files you
    are authorized to read. Each label is independent. No profile, registry,
    network or stored session is consulted or changed. Use GenomeTables for a
    registered genome. Check index provenance before use. Older indexes are
    rejected unless you explicitly set allow_older_index=True.
    """

    def __init__(
        self,
        vcfs: Mapping[str, File],
        *,
        genome_build: str,
        beds: Mapping[str, File] | None = None,
        samples: Mapping[str, str] | None = None,
        allow_older_index: bool = False,
    ):
        if not vcfs or not all(isinstance(k, str) and k.strip() for k in vcfs):
            raise ValueError("Supply at least one VCF with a nonempty label.")
        if not isinstance(allow_older_index, bool):
            raise ValueError("allow_older_index must be boolean.")
        self._allow_older_index = allow_older_index
        self._build = normalize_build(genome_build)
        self._files = {label: Path(path) for label, path in vcfs.items()}
        self._beds = {label: Path(path) for label, path in (beds or {}).items()}
        self._samples = dict(samples or {})
        if (self._beds.keys() | self._samples.keys()) - self._files.keys():
            raise ValueError("Every sample and BED label must identify a supplied VCF.")
        if not all(isinstance(name, str) and name for name in self._samples.values()):
            raise ValueError("Select VCF samples by name.")
        self._stack = ExitStack()
        self._streams = WeakSet()
        self._readers: dict[str, TabixCalls] = {}

    @property
    def genome_build(self) -> str:
        return self._build

    def __enter__(self) -> Self:
        if self._readers:
            raise RuntimeError("Callsets is already open.")
        with ExitStack() as stack:
            readers = {}
            sources: dict[Path, TabixCalls] = {}
            masks: dict[Path, IntervalMask] = {}
            for label, path in self._files.items():
                bed = self._beds.get(label)
                if bed is not None and bed not in masks:
                    masks[bed] = read_mask(
                        bed.expanduser(), None, genome_build=self.genome_build
                    )
                # The adjacent index belongs to this path, even for a symlink.
                path = path.expanduser().absolute()
                if path not in sources:
                    sources[path] = TabixCalls(
                        stack,
                        path,
                        self.genome_build,
                        allow_older_index=self._allow_older_index,
                    )
                reader = sources[path]
                reader.select(
                    label,
                    self._samples.get(label),
                    masks[bed] if bed is not None else None,
                )
                readers[label] = reader
            self._stack = stack.pop_all()
            self._readers = readers
        return self

    def __exit__(self, *exc: Any) -> None:
        self._readers = {}
        for stream in list(self._streams):
            self._stack.callback(stream.close)
        self._streams.clear()
        self._stack.close()

    @contextmanager
    def _tracked(self, stream):
        # A caller can retain a paused generator after leaving the context.
        self._streams.add(stream)
        try:
            yield stream
        finally:
            self._streams.discard(stream)
            stream.close()

    def _open(self) -> dict[str, TabixCalls]:
        if not self._readers:
            raise RuntimeError("Use Callsets inside a with block.")
        return self._readers

    @property
    def inputs(self) -> dict[str, dict[str, Any]]:
        """Sample and index metadata, including uncompressed BED hashes when supplied."""
        return {
            label: {
                "sample_name": reader.columns[label].name,
                "genome_build": self.genome_build,
                "header_build": reader.header_build,
                "vcf_bytes": reader.version[2],
                "index_type": reader.index.suffix[1:],
                "index_older_than_vcf": reader.index_version[3] < reader.version[3],
                **(
                    {"bed_sha256": mask.digest}
                    if (mask := reader.columns[label].mask)
                    else {}
                ),
            }
            for label, reader in self._open().items()
        }

    def query(
        self,
        chrom: str | int,
        pos: int,
        end: int | None = None,
        *,
        ref: str | None = None,
        alt: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """One-based inclusive region, grouped by label. Optional genomic REF/ALT add allele links.

        Each group contains records, coverage_state and, for a supplied BED,
        mask_overlap (full, partial or none) and mask_covered_bases. Each record
        has the same measures for its own span, raw FORMAT fields in sample,
        info_raw, ordered alts and allele_counts [REF, ALT1, ...] or None for
        incomplete calls. Keep failed and conflicting calls for review.

        Scope is overlaps returned by the supplied tabix/CSI index. An index
        can omit long events with implicit spans. Missing calls, absent contigs
        and BED coverage by themselves never establish a genotype.
        """
        site = query_site(chrom, pos, end, ref, alt, self.genome_build)
        return query_calls(self._open(), site)

    @staticmethod
    def decode(
        records: Iterable[str] | Iterable[VariantRecord],
        chrom: str | int,
        pos: int,
        end: int | None = None,
        *,
        genome_build: str,
        sample: str | None = None,
        header: str | Iterable[str] | VariantHeader | None = None,
        ref: str | None = None,
        alt: str | None = None,
    ) -> dict[str, Any]:
        """Return one query() sample group from VCF lines or pysam VariantRecord objects.

        group = Callsets.decode(rows, "1", 101, 120, genome_build="GRCh38",
                                header=vcf.header, sample="A")
        result = project_haplotypes(group, reference)

        Supply the VCF header including #CHROM as text, lines or a pysam
        VariantHeader. It may instead precede the text rows or come from
        the first live record. Pass header explicitly for an empty iterator.
        Select a sample by name for multi-sample input. Use one unchanged
        header. Live values follow pysam's VCF serialization after edits.

        Consumes the caller's stream once, keeping overlapping records in
        input order. Coordinates are one-based inclusive. Supply ref and alt
        together for allele links. No index, BED or quality filtering.
        Empty results describe only the supplied records.
        """
        build = normalize_build(genome_build)
        site = query_site(chrom, pos, end, ref, alt, build)
        return decode_calls(records, site, build, sample, header)

    @staticmethod
    def decoder(
        header: str | Iterable[str] | VariantHeader,
        *,
        genome_build: str,
        sample: str | None = None,
    ) -> CallDecoder:
        """Bind a VCF header and sample once for many caller-selected windows.

        decode = Callsets.decoder(vcf.header, genome_build="GRCh38", sample="A")
        group = decode(records, "1", 101, 120)

        Each call takes data lines or live records and the same coordinates
        and optional ref, alt as decode(). Text headers are snapshotted.
        A supplied pysam header must remain unchanged. Drop the decoder
        when done with this source.
        """
        return CallDecoder(header, normalize_build(genome_build), sample)

    def iter_alleles(
        self,
        chrom: str | int | None = None,
        start: int = 1,
        end: int | None = None,
        *,
        trim: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """Stream the union of literal A/C/G/T ALTs in the supplied callsets.

        With no region, visit all contigs in lexical chromosome-key order.
        Otherwise include alleles whose anchor falls in [start, end] (one-based).
        Each row has chrom, pos, ref, alt and samples. Each group's records
        list contains only that ALT's observations. Inspect alt_index, copies,
        basis, original FORMAT and FILTER. No matching ALT leaves an empty
        list, including at reference blocks. Only explicit calls give dosages.

        Exact by default. trim=True removes common sequence, keeps the VCF
        anchor and checks shared reference bases. No repeat realignment.
        Missing, symbolic and spanning-deletion ALTs never form literal keys.
        Use query for all overlapping records at a particular locus.
        """
        readers = self._open()
        if not isinstance(trim, bool):
            raise ValueError("trim must be boolean.")
        if chrom is None:
            if start != 1 or end is not None:
                raise ValueError("Provide a chromosome with coordinate limits.")
            contigs = sorted(
                {
                    chromosome_key(c)
                    for r in dict.fromkeys(readers.values())
                    for c in r.contigs
                }
            )
            if not contigs:
                _check_empty_scan(readers)
            stop = 2**31 - 1
        else:
            region = query_site(chrom, start, 2**31 - 1 if end is None else end, None, None, self.genome_build)
            contigs = [chromosome_key(region.chrom)]
            start, stop = region.pos, region.end
        for name in contigs:
            if readers is not self._open():
                raise RuntimeError("Reopen the scan in this Callsets context.")
            stream = sweep(readers, name, start, stop, trim)
            with self._tracked(stream):
                yield from stream

    def match_alleles(
        self,
        sites: File,
        chrom: str | int | None = None,
        start: int = 1,
        end: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Match sample ALT lists to a local, indexed eight-column VCF on the same build.

        for hit in calls.match_alleles("annotations.vcf.gz", "2"):
            for record in hit["samples"]["sample"]["records"]:
                print(hit["pos"], record["copies"], hit["sites"][0]["id"])

        Like iter_alleles, with an added sites list containing every matching
        annotation, its one-based alt_index and raw INFO. Match literal A/C/G/T
        REF and ALT sequences at the same position, case-insensitively. The
        anchor must be in the one-based inclusive interval. No normalization,
        liftover, quality filtering or carriage requirement. Check copies in
        sample records. Missing calls and uncarried ALTs can match. Empty
        records only indicate absence of the exact ALT. Use join_sites for
        general overlaps and for retaining unmatched sites.
        """
        from .active_genome_index.allele_intersection import intersect
        from .active_genome_index.indexed_vcf import IndexedVCF
        from .active_genome_index.panel_positions import region

        readers = self._open()
        first, last = region(chrom, start, end)

        def scan():
            with ExitStack() as stack:
                source = IndexedVCF(
                    stack, Path(sites), self.genome_build,
                    allow_older_index=self._allow_older_index, sites_only=True,
                )
                contigs = (
                    sorted({chromosome_key(name) for name in source.contigs})
                    if chrom is None else [chromosome_key(str(chrom))]
                )
                if not contigs:
                    _check_empty_scan(readers)
                for name in contigs:
                    yield from intersect(readers, source, name, first, last)

        with self._tracked(scan()) as stream:
            yield from stream

    def join_sites(
        self,
        sites: File | SiteRows,
        *,
        columns: Mapping[str, str] | None = None,
        overlaps_only: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """Join a TSV, sites-only VCF, mappings or a pandas DataFrame to all callsets.

        Map chrom, pos and optional end, ref and alt to input column names.
        Frame indexes are ignored and missing cells become empty. Rows retain
        their original cells as text, one-based site_number and a
        samples mapping as in query(). A missing position or mapped end
        yields an explicit reason. Omit end to infer the span from REF.
        overlaps_only drops sites without records in any callset. Leaving the
        Callsets context releases open input files even for a partial join.
        """
        with closing(self._joined(sites, columns, overlaps_only)) as rows:
            for number, header, site, calls in rows:
                yield {
                    "site_number": number,
                    "site": dict(zip(header, site.fields, strict=True)),
                    "samples": calls,
                }

    def base_calls(
        self,
        sites: File | SiteRows,
        *,
        columns: Mapping[str, str] | None = None,
        reference: Fetch | None = None,
        fields: Sequence[str] = (),
    ) -> Iterator[dict[str, Any]]:
        """Stream flat base observations for points or single REF/ALT SNVs.

        rows = panel.base_calls(sites, reference=fasta.fetch, fields=["DP", "GQ"])
        frame = pandas.DataFrame.from_records(rows)

        Use join_sites inputs. One row per site, source and overlapping record,
        including explicit misses. bases preserves GT order, separators and
        ploidy. Only a single resolved record with target REF and ALT supplies
        ref_copies, alt_copies and other_copies. Filter on record_count, status,
        filter, mask_overlap and sample fields yourself. A count is an observed
        genotype, not a callability or quality decision.

        Provide a matching reference fetch(chrom, start, stop) returning text
        for a zero-based half-open slice using the site's chromosome spelling.
        This checks record REF and is needed for gVCF bases beyond the anchor.
        No substitution of a block anchor, target REF or BED for missing calls.
        Indels, symbolic calls and ambiguous overlaps need separate review.
        """
        names = field_names(fields)
        if reference is not None and not callable(reference):
            raise ValueError("Supply a reference fetch function such as fasta.fetch.")

        def project():
            with closing(self._joined(sites, columns, False)) as rows:
                for number, _, site, calls in rows:
                    yield from base_rows(number, site, calls, reference, names)

        # A partially consumed site may still hold another label and an
        # external reference callback. Stop before either can outlive us.
        with self._tracked(project()) as stream:
            yield from stream

    def _joined(
        self,
        sites: File | SiteRows,
        columns: Mapping[str, str] | None,
        overlaps_only: bool,
    ):
        readers = self._open()
        mapping = dict(columns) if columns is not None else None
        if mapping is not None and (
            not {"chrom", "pos"} <= mapping.keys()
            or mapping.keys() - {"chrom", "pos", "end", "ref", "alt"}
        ):
            raise ValueError("Map chrom, pos and optional end, ref and alt.")
        if not isinstance(overlaps_only, bool):
            raise ValueError("overlaps_only must be boolean.")
        samples = tuple(reader.bounds for reader in dict.fromkeys(readers.values()))
        if isinstance(sites, (str, os.PathLike)):
            source = self._tracked(_file_sites(Path(sites), mapping, self.genome_build, samples))
        else:
            # The caller owns the input iterable.
            source = nullcontext(_mapped_sites(sites, mapping, self.genome_build, samples))
        with source as items:
            for number, (header, site) in enumerate(items, 1):
                if readers is not self._open():
                    raise RuntimeError("Reopen the query in this Callsets context.")
                if site.pos:
                    calls = query_calls(readers, site)
                else:
                    calls = {
                        label: {
                            "sample_name": reader.columns[label].name,
                            "records": [],
                            "reason": "missing_coordinates",
                            "coverage_state": "out_of_scope_for_input",
                        }
                        for label, reader in readers.items()
                    }
                if not overlaps_only or any(
                    group["records"] for group in calls.values()
                ):
                    yield number, header, site, calls
