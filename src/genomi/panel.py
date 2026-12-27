"""Stream raw multi-sample genotype matrices from a user-supplied local VCF."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import ExitStack, closing, contextmanager
from numbers import Integral
from pathlib import Path
from typing import Any, Self
from weakref import WeakSet

import numpy as np

from .active_genome_index.genotype_matrix import GenotypeBatch, genotype_batch
from .active_genome_index.indexed_vcf import IndexedVCF
from .active_genome_index.panel_arrays import panel_arrays
from .runtime.liftover import normalize_build
from .tables import File

__all__ = ["GenotypePanel"]

_MAX = 2**31 - 1


def _region(chrom: str | int | None, start: int, end: int | None):
    stop = _MAX if end is None else end
    if not all(
        isinstance(x, Integral) and not isinstance(x, bool) for x in (start, stop)
    ):
        raise ValueError("Use one-based inclusive integer coordinates.")
    start, stop = int(start), int(stop)
    if not 1 <= start <= stop <= _MAX:
        raise ValueError("Use one-based inclusive integer coordinates.")
    if chrom is None and (start != 1 or end is not None):
        raise ValueError("Provide a chromosome with coordinate limits.")
    if chrom is not None and (
        isinstance(chrom, bool)
        or not isinstance(chrom, (str, Integral))
        or not str(chrom).strip()
        or any(c.isspace() for c in str(chrom))
        or str(chrom) in {".", "chr"}
    ):
        raise ValueError("Supply a chromosome name.")
    return start, stop


def _records(
    lines: Iterator[str],
    name: str,
    start: int,
    stop: int,
    width: int,
    columns: tuple[int, ...] | None,
):
    take = np.asarray(columns, dtype=np.intp) if columns is not None else None
    for raw in lines:
        row = raw.split("\t", 9)
        if len(row) != 10 or row[0] != name or row[9].count("\t") != width - 1:
            raise ValueError(
                "Indexed VCF record disagrees with contig or sample count."
            )
        if not (row[1].isascii() and row[1].isdecimal() and 1 <= int(row[1]) <= _MAX):
            raise ValueError("Expected a placed VCF record.")
        # A tabix overlap may start upstream. This is a POS scan.
        if not start <= int(row[1]) <= stop:
            continue
        if row[3] in {"", "."} or (
            row[4] != "." and any(a in {"", "."} for a in row[4].split(","))
        ):
            raise ValueError("Invalid VCF REF or ALT field.")
        if take is not None:
            row[9] = _select_samples(row[9], width, take)
        yield row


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


class GenotypePanel:
    """Read genotype, phase and dosage matrices in batches or as temporary NumPy files.

    with GenotypePanel("cohort.vcf.gz", genome_build="GRCh38") as panel:
        for batch in panel.batches("1", 10, 4000):
            print(batch.samples, batch.pos, batch.gt.shape)
            print(batch.dosage(1), batch.phased, batch.field("PS"))

    Uses only a supplied local file and one adjacent .tbi or .csi. Pass
    samples=["b", "a"] to select columns in that order. Omitting samples
    includes every sample. Only supply data you are authorized to read.
    The index and VCF must correspond. Explicitly verify the pair before
    overriding allow_older_index. No approval, registry or network state
    is read or changed. Use Callsets for cross-file joins and BED masks.
    """

    def __init__(
        self,
        vcf: File,
        *,
        genome_build: str,
        samples: Sequence[str] | None = None,
        allow_older_index: bool = False,
    ):
        if not isinstance(allow_older_index, bool):
            raise ValueError("allow_older_index must be boolean.")
        if samples is not None and (
            not isinstance(samples, Sequence)
            or isinstance(samples, (str, bytes))
            or not samples
            or not all(isinstance(x, str) and x for x in samples)
            or len(set(samples)) != len(samples)
        ):
            raise ValueError("Supply a sequence of unique sample names.")
        self._selection = tuple(samples) if samples is not None else None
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
            if self._selection is not None and self._selection != reader.samples:
                by_name = {x: i for i, x in enumerate(reader.samples)}
                if any(x not in by_name for x in self._selection):
                    raise ValueError("Requested sample is missing from VCF header.")
                self._columns = tuple(by_name[x] for x in self._selection)
            else:
                self._columns = None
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

    def batches(
        self,
        chrom: str | int | None = None,
        start: int = 1,
        end: int | None = None,
        *,
        batch_size: int = 512,
    ) -> Iterator[GenotypeBatch]:
        """Yield up to batch_size records at a time, by one-based inclusive POS.

        No filtering, splitting, deduplication or filling of missing genotypes.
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
        """
        reader = self._open()
        if (
            not isinstance(batch_size, Integral)
            or isinstance(batch_size, bool)
            or batch_size < 1
        ):
            raise ValueError("batch_size must be a positive integer.")
        start, stop = _region(chrom, start, end)
        reader.check()
        names = self.contigs if chrom is None else reader.aliases(str(chrom))
        for name in names:
            if reader is not self._open():
                raise RuntimeError("Reopen the scan in this GenotypePanel context.")
            stream = self._scan(reader, name, start, stop, int(batch_size))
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
        matrices: Sequence[str] | None = None,
        numeric_fields: Sequence[str] | None = None,
        max_bytes: int = 1 << 30,
        batch_size: int = 512,
    ) -> Iterator[Path]:
        """Share temporary NumPy genotype, phase and ALT dosage files with local analysis code.

        Use within a GenotypePanel context. Two scans select the same rows as
        batches(), padding across batches and contigs to the widest observed GT.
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
        start, stop = _region(chrom, start, end)
        selection = {
            "genome_build": self.genome_build,
            "header_build": self.header_build,
            "chrom": None if chrom is None else str(chrom),
            "start": start,
            "end": stop if end is not None else None,
        }

        def scan():
            return self.batches(chrom, start, end, batch_size=batch_size)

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

    def _scan(self, reader: IndexedVCF, name: str, start: int, stop: int, size: int):
        samples = self.samples
        rows = []
        with closing(reader.lines(name, start, stop)) as stream:
            for row in _records(
                stream, name, start, stop, len(reader.samples), self._columns
            ):
                rows.append(row)
                if len(rows) == size:
                    reader.check()
                    yield genotype_batch(rows, samples)
                    rows.clear()
            if rows:
                reader.check()
                yield genotype_batch(rows, samples)
