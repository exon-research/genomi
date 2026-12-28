"""Stream raw multi-sample genotype matrices from a user-supplied local VCF."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, closing, contextmanager
from numbers import Integral
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self
from weakref import WeakSet

from .active_genome_index import panel_positions, panel_records
from .active_genome_index.genotype_matrix import (
    GenotypeBatch,
    PaddedCallLimit,
    genotype_batch,
)
from .active_genome_index.indexed_vcf import IndexedVCF
from .active_genome_index.packed_batch import (
    PackedGenotypeBatch,
    PackedProjection,
    packed_batch,
)
from .active_genome_index.panel_alignment import PanelAlignment, Source, aligned_batches
from .active_genome_index.panel_arrays import panel_arrays
from .active_genome_index.panel_phase import PhaseBlocks, collect_phase_blocks
from .active_genome_index.panel_positions import Positions
from .coordinates import chromosome_key
from .runtime.liftover import LocalChainPair, normalize_build
from .tables import File

if TYPE_CHECKING:
    from pysam import VariantRecord

__all__ = ["GenotypePanel"]


def _batch_size(value: int) -> int:
    if not isinstance(value, Integral) or isinstance(value, bool) or value < 1:
        raise ValueError("batch_size must be a positive integer.")
    return int(value)


class GenotypePanel:
    """Read genotype, phase and dosage matrices in batches or as temporary NumPy files.

    with GenotypePanel("cohort.vcf.gz", genome_build="GRCh38") as panel:
        for batch in panel.batches("1", 10, 4000):
            print(batch.samples, batch.pos, batch.gt.shape)
            print(batch.alleles(), batch.dosage(1), batch.phased, batch.field("PS"))

    Use GenotypePanel.decode for existing pysam records. The indexed reader
    uses only a supplied local file and one adjacent .tbi or .csi. Pass
    samples=["b", "a"] to select columns in that order. Omitting samples
    includes every sample. Only supply data you are authorized to read.
    The index and VCF must correspond. Explicitly verify the pair before
    overriding allow_older_index. No approval, registry or network state
    is read or changed. Use GenotypePanel.align for shared allele rows and sample
    columns across cohorts. Callsets handles per-sample overlaps and BED masks.
    """

    def __init__(
        self,
        vcf: File,
        *,
        genome_build: str,
        samples: Iterable[str] | None = None,
        allow_older_index: bool = False,
    ):
        if not isinstance(allow_older_index, bool):
            raise ValueError("allow_older_index must be boolean.")
        self._selection = panel_records.sample_selection(samples)
        self._build = normalize_build(genome_build)
        self._file = Path(vcf)
        self._allow_older_index = allow_older_index
        self._reader: IndexedVCF | None = None
        self._columns: tuple[int, ...] | None = None
        self._stack = ExitStack()
        self._streams = WeakSet()

    def __enter__(self) -> Self:
        if self._reader is not None:
            raise RuntimeError("GenotypePanel is already open.")
        with ExitStack() as stack:
            reader = IndexedVCF(
                stack,
                self._file,
                self._build,
                allow_older_index=self._allow_older_index,
            )
            self._columns = panel_records.selected_columns(
                reader.samples, self._selection
            )
            self._reader = reader
            self._stack = stack.pop_all()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._reader = None
        for stream in list(self._streams):
            stream.close()
        self._stack.close()

    def _open(self) -> IndexedVCF:
        if self._reader is None:
            raise RuntimeError("Use GenotypePanel inside a with block.")
        return self._reader

    @property
    def samples(self) -> tuple[str, ...]:
        """Selected columns, in matrix order."""
        reader = self._open()
        return self._selection or reader.samples

    @property
    def contigs(self) -> tuple[str, ...]:
        """Contigs present in the supplied index, in index order."""
        return tuple(self._open().reader.contigs)

    @property
    def genome_build(self) -> str:
        return self._build

    @property
    def header_build(self) -> str | None:
        """Assembly inferred from the header when available."""
        return self._open().header_build

    @staticmethod
    def decode(
        records: Iterable[VariantRecord],
        *,
        genome_build: str,
        samples: Iterable[str] | None = None,
        batch_size: int = 512,
        packed: bool = False,
    ) -> Iterator[GenotypeBatch | PackedGenotypeBatch]:
        """Decode an existing stream of pysam VariantRecord objects into NumPy batches.

        with pysam.VariantFile("study.bcf") as source:
            kept = (r for r in source if tuple(r.filter) == ("PASS",))
            for b in GenotypePanel.decode(kept, genome_build="GRCh38"):
                print(b.samples, b.pos, b.dosage())

        The caller owns the input. Use records from a single unchanged header.
        Preserve stream order, duplicates and edits as serialized by pysam to VCF,
        including its float precision and missing-value conventions. Use batches()
        on an indexed VCF when the original field text matters. No index, sorting,
        disk export or filtering. Each output covers a single contig and uses the
        selected sample order. Omit samples for all columns. An empty iterable
        yields no batches and provides no record header to validate.
        Use packed=True to retain compact calls as in batches().
        """
        from .active_genome_index.panel_stream import decode_records

        if not isinstance(packed, bool):
            raise ValueError("packed must be boolean.")
        return decode_records(
            records,
            normalize_build(genome_build),
            panel_records.sample_selection(samples),
            _batch_size(batch_size),
            packed=packed,
        )

    @staticmethod
    def align(
        panels: Mapping[str, GenotypePanel],
        chrom: str | int,
        start: int = 1,
        end: int | None = None,
        *,
        positions: Iterable[int] | None = None,
        join: str = "inner",
        shared: bool = False,
        batch_size: int = 512,
        snv_chains: File | LocalChainPair | None = None,
    ) -> Iterator[PanelAlignment]:
        """Stream aligned literal ALT rows across two or more open panels.

        with GenotypePanel(a, genome_build="GRCh38") as x, GenotypePanel(b, genome_build="GRCh38") as y:
            for block in GenotypePanel.align({"x": x, "y": y}, "1", shared=True):
                print(block.pos, block.ref, block.alt, block.shared_samples)
                left = block["x"]
                print(left.dosage(), block["y"].dosage())
                print(left.filters, left.fields("FT"))
                print(left.numeric_fields("DP")["DP"].values)
                depth = left.allele_field("AD")  # Number=R
                print(depth.ref, depth.alt)
                keep = (left.position_count == 1) & left.biallelic

        Match exact POS, REF and individual ALT sequences (ACGT, case insensitive)
        before decoding GT. Use join="outer" for the union. No normalization,
        strand flips, filtering, block expansion or missing-to-reference fill.
        A shared name is an ID match only. Confirm identity before comparing.
        For each source, position_count counts all records at POS, including
        those with other alleles. Use the mask above per file to exclude
        duplicate positions and multiallelic records. match_count counts
        exact matches. Absent or duplicate matches have no dosage or fields.
        Pass shared=True here to decode only common sample names in first-panel
        order, including batch.gt, phase and all FORMAT fields. No common
        names then raises ValueError. Otherwise each source keeps its selected
        columns and individual methods can project with shared=True.
        fields() and numeric_fields() keep source lists. allele_field() selects
        the matched ALT for numeric Number=A or R, plus REF for Number=R.
        See source.batch and source.indices for original genotypes and phase.

        To join GRCh37 and GRCh38 SNVs, set snv_chains to a local directory
        containing hg19ToHg38.over.chain.gz and hg38ToHg19.over.chain.gz.
        To reuse both indexes, supply a LocalChainPair instead. Its source
        build must match the first panel. The pair retains its original
        chain bytes' digests even if the files on disk change.
        The first panel sets the input and output coordinates. Consider only
        A/C/G/T substitutions with unique reciprocal mappings on the same
        chromosome. Complement reverse-strand keys for matching. Preserve
        each original record and its allele indices. No REF/ALT swapping.

        In this mode use join="left" to inspect all literal SNVs from the
        first panel, including failed mappings. block.liftover.pos and
        .strand are aligned with block.pos. Zero and "" mean no accepted
        mapping. Inspect position_count and match_count separately. Chain
        digests are in block.liftover.chain_sha256, forward then return.
        The default inner join includes only matches in every panel.
        """
        if (
            not isinstance(panels, Mapping)
            or len(panels) < 2
            or not all(
                isinstance(k, str) and k.strip() and isinstance(v, GenotypePanel)
                for k, v in panels.items()
            )
        ):
            raise ValueError("Supply two or more named, open GenotypePanel instances.")
        inputs = dict(panels)
        builds = list(dict.fromkeys(p.genome_build for p in inputs.values()))
        if snv_chains is None:
            if len(builds) != 1:
                raise ValueError(
                    "Panels must use the same genome build. For cross-build SNVs supply snv_chains."
                )
            if join not in ("inner", "outer"):
                raise ValueError("join must be 'inner' or 'outer'.")
        elif len(builds) != 2 or join not in ("inner", "left"):
            raise ValueError("snv_chains requires two builds and join='inner' or 'left'.")
        if chrom is None:
            raise ValueError("Provide one chromosome for alignment.")
        start, stop = panel_positions.region(chrom, start, end)
        wanted = panel_positions.targets(chrom, start, stop, positions)
        sites = (
            None
            if wanted is None
            else wanted.get(chromosome_key(str(chrom)), frozenset())
        )
        size = _batch_size(batch_size)
        sources = {
            k: Source(p._open(), p.samples, p._columns) for k, p in inputs.items()
        }
        chain = None
        if isinstance(snv_chains, LocalChainPair):
            if (snv_chains.source_build, snv_chains.target_build) != tuple(builds):
                raise ValueError("Chain direction must match the panel builds in order.")
            chain = snv_chains
        elif snv_chains is not None:
            chain = LocalChainPair(snv_chains, *builds)
        stream = aligned_batches(
            sources,
            str(chrom),
            start,
            stop,
            sites,
            join == "outer",
            size,
            shared_only=shared,
            chain=chain,
            left=join == "left",
        )
        # The stream owns our only reference to the snapshot and selection.
        del wanted, sites, positions, chain, snv_chains
        with ExitStack() as stack:
            for p in inputs.values():
                p._streams.add(stream)
                stack.callback(p._streams.discard, stream)
            yield from stack.enter_context(closing(stream))

    def batches(
        self,
        chrom: str | int | None = None,
        start: int = 1,
        end: int | None = None,
        *,
        positions: Positions | None = None,
        batch_size: int = 512,
        packed: bool = False,
    ) -> Iterator[GenotypeBatch | PackedGenotypeBatch]:
        """Yield up to batch_size records at a time, by one-based inclusive POS.

        Use positions=[100, 5000] with a chromosome or positions={"1": [100],
        "2": [5000]} across chromosomes. Select exact POS before decoding GT.
        Use indexed VCFs with unpadded decimal POS. The index can omit
        zero-padded records. Repeated requests do not change the output. Keep all
        records starting at a selected position. Check REF and ALT separately.
        No quality filtering, splitting or filling of missing genotypes.
        A chromosome request includes available chr aliases, separated by
        contig. With no arguments, scan the full index. A missing contig
        yields no rows. Absence does not establish a genotype.

        Arrays are indexed by record, then selected sample. gt and phase
        have a final copy axis, padded per batch (-2 padding, -1 missing
        allele or omitted first separator). Check batch.called, batch.phased,
        batch.ploidy, batch.filters and batch.field("FT") as appropriate.
        batch.dosage(i) counts the VCF allele at index i, with NaN for an
        incomplete GT, an absent index or a called placeholder. Allele indices
        are local to each record. batch.alt is the original ALT column.

        With packed=True keep site columns and compact calls. Access selected
        zero-based rows with gt, phase = batch.calls.unpack([0, 2]). Uniform
        complete 0/1 diploids use two bits per sample plus row padding.
        batch.unpack() restores all selected FORMAT text and usual methods.
        Use batch.pack() to compact an existing regular batch.
        """
        start, stop = panel_positions.region(chrom, start, end)
        wanted = panel_positions.targets(chrom, start, stop, positions)
        if not isinstance(packed, bool):
            raise ValueError("packed must be boolean.")
        yield from self._batches(chrom, start, stop, batch_size, wanted, packed=packed)

    def phase_blocks(
        self,
        chrom: str | int,
        start: int = 1,
        end: int | None = None,
        *,
        positions: Iterable[int] | None = None,
        max_calls: int = 1_000_000,
        batch_size: int = 512,
    ) -> PhaseBlocks:
        """Compare reported diploid copies across one contig in a single result.

        import numpy as np
        p = panel.phase_blocks("1", 100, 5000)
        for i, j in np.argwhere(p.block >= 0):
            a, b = p.gt[i, j, :2]
            if p.offset[i, j]:
                a, b = b, a
            print(p.samples[j], p.block[i, j], p.pos[i], a, b)

        Compare the two allele columns only within equal nonnegative block
        IDs in this result. Check p.block against p.UNLINKED, p.CONFLICT,
        p.UNSUPPORTED, p.INCOMPLETE and p.NON_DIPLOID for other calls.
        Source allele indices are local to each row. Inspect p.ref, p.alt,
        p.filters, p.formats and p.fields("FT", "PS", "PSL") alongside p.gt.

        Uses the inclusive POS selection of batches(). Only selected records
        can bridge or contradict a block, including homozygotes. Ordered GT
        without PS or PSL shares an implicit set per sample. A missing value
        for a declared set gives no such link. Scalar PS declared as String
        uses exact labels, so 01 and 1 are distinct. Conflicts concern copy order
        only. No quality filtering, allele reconciliation or inference of
        physical phase.

        max_calls bounds the selection to that many diploid calls (records
        times samples). Wider GTs count their padded slots against twice this
        limit. For larger panels select fewer samples, a region or positions.
        batch_size affects reading only. Ambiguous contig aliases raise.
        """
        if chrom is None:
            raise ValueError("Provide one chromosome for phase blocks.")
        if (
            not isinstance(max_calls, Integral)
            or isinstance(max_calls, bool)
            or max_calls < 1
        ):
            raise ValueError("max_calls must be a positive integer.")
        max_calls = int(max_calls)
        start, stop = panel_positions.region(chrom, start, end)
        wanted = panel_positions.targets(chrom, start, stop, positions)
        names = self._open().aliases(str(chrom))
        if len(names) > 1:
            raise ValueError(
                "Multiple contig aliases. Resolve the contig before comparing copies."
            )
        samples = self.samples
        size = min(_batch_size(batch_size), max(1, max_calls // len(samples)))
        budget = PaddedCallLimit(max_calls)
        with closing(self._batches(chrom, start, stop, size, wanted, budget)) as stream:
            return collect_phase_blocks(
                stream, names[0] if names else str(chrom), samples, text_ps=self._open().text_ps
            )

    def _batches(
        self,
        chrom: str | int | None,
        start: int,
        stop: int,
        batch_size: int,
        wanted: panel_positions.Targets | None,
        budget: PaddedCallLimit | None = None,
        *,
        packed: bool = False,
    ) -> Iterator[GenotypeBatch | PackedGenotypeBatch]:
        """Reuse a validated selection without reinterpreting canonical contig keys."""
        reader = self._open()
        batch_size = _batch_size(batch_size)
        reader.check()
        names = self.contigs if chrom is None else reader.aliases(str(chrom))
        for name in names:
            if reader is not self._open():
                raise RuntimeError("Reopen the scan in this GenotypePanel context.")
            sites = None if wanted is None else wanted.get(chromosome_key(name))
            if wanted is not None and not sites:
                continue
            stream = self._scan(reader, name, start, stop, batch_size, sites, budget, packed)
            self._streams.add(stream)
            try:
                yield from stream
            finally:
                stream.close()
                self._streams.discard(stream)
        reader.check()

    @contextmanager
    def arrays(
        self,
        chrom: str | int | None = None,
        start: int = 1,
        end: int | None = None,
        *,
        workspace: File,
        positions: Positions | None = None,
        matrices: Sequence[str] | None = None,
        numeric_fields: Sequence[str] | None = None,
        max_bytes: int = 1 << 30,
        batch_size: int = 512,
    ) -> Iterator[Path]:
        """Share temporary NumPy genotype, phase and ALT dosage files with local analysis code.

        Use within a GenotypePanel context. Two scans select the same rows as
        batches(), padding across batches and contigs to the widest observed GT.
        The optional positions selector is consumed once and reused across scans.
        The manifest fingerprints distinct requested positions, including misses.
        The chosen workspace must be a private local directory. Its temporary
        subdirectory is removed on context exit. Finish reading before leaving.

        By default, write gt, phase, called and dosage. Set matrices to a list
        of names to write only those arrays. Keep all row, sample and FORMAT
        tables for interpreting the selected values. With numeric_fields,
        write additional float64 FORMAT values and their original lengths as
        in batch.numeric_fields(), padded across the selection. Pass
        matrices=[] to request only numeric FORMAT fields.

        with panel.arrays("1", 100, 5000, workspace=work, matrices=["dosage"]) as folder:
            copies = np.load(folder / "dosage.npy", mmap_mode="r")

        dosage rows correspond to alleles.tsv, one row per original ALT.
        gt, phase and called rows correspond to records.tsv, including records
        without an ALT. Columns match samples.tsv. Check format.tsv for extra
        FORMAT fields including FT and PS. See manifest.json for dimensions,
        missing data, checksums and scope. No filters applied. Use batches()
        instead when the selected data would exceed max_bytes (default 1 GiB).
        """
        start, stop = panel_positions.region(chrom, start, end)
        wanted = panel_positions.targets(chrom, start, stop, positions)
        selection = {
            "genome_build": self.genome_build,
            "header_build": self.header_build,
            "chrom": None if chrom is None else str(chrom),
            "start": start,
            "end": stop if end is not None else None,
        }

        if wanted is not None:
            selection["positions"] = panel_positions.receipt(wanted)

        def scan():
            return self._batches(chrom, start, stop, batch_size, wanted)

        with panel_arrays(
            scan,
            self.samples,
            workspace,
            max_bytes,
            selection,
            matrices,
            numeric_fields,
        ) as path:
            yield path

    def _scan(
        self,
        reader: IndexedVCF,
        name: str,
        start: int,
        stop: int,
        size: int,
        sites: frozenset[int] | None,
        budget: PaddedCallLimit | None,
        packed: bool,
    ):
        samples = self.samples
        rows = []
        projection = (
            PackedProjection(len(reader.samples), self._columns)
            if packed and self._columns is not None
            else None
        )

        def batch():
            reader.check()
            result = (
                packed_batch(rows, samples, projection)
                if packed
                else genotype_batch(rows, samples, budget)
            )
            rows.clear()
            return result

        with closing(
            panel_records.region_records(
                reader, name, start, stop, None if packed else self._columns, sites
            )
        ) as stream:
            for row in stream:
                if projection is not None:
                    projection.project(rows, row)
                rows.append(row)
                if len(rows) == size:
                    yield batch()
        if rows:
            yield batch()
