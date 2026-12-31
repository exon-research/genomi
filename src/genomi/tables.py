"""Compose complete Genomi tables in Python with a local session or a synchronous host.

    with GenomeTables() as genome:
        table = genome.join_sites([{"chrom": "1", "pos": 100}], genome_build="GRCh38")
        for row in table:
            print(row["site"], row["records"])

For a separate Genomi process with a shared working directory, pass
GenomeTables(call, workspace=...) where call(name, params) returns the decoded
operation result. Both processes need the same absolute paths. Neither mode
selects a genome, grants access, installs data or changes scientific filters.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack
from numbers import Integral
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, BinaryIO, Self, Union
from weakref import WeakKeyDictionary, WeakSet

from .capabilities.prs import review_file

if TYPE_CHECKING:
    import pandas as pd

__all__ = ["EvidenceTable", "GenomeTables", "TableError"]

Result = dict[str, Any]
File = str | os.PathLike[str]
SiteRows = Union[Iterable[Mapping[str, Any]], "pd.DataFrame"]


class TableError(ValueError):
    """The operation failed or did not produce an intact table on the selected snapshot."""

    def __init__(self, message: str, result: Result):
        super().__init__(message)
        self.result = result


def _fingerprint(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _open_table(path: Path, result: Result) -> BinaryIO:
    try:
        return path.open("rb")
    except OSError as error:
        raise TableError("Cannot open the exported evidence table.", result) from error


_BLOCK_SIZE = 128 * 1024


def _contents(stream: BinaryIO) -> tuple[str, tuple[bytes, ...]]:
    """Record block boundaries during the full receipt check."""
    total = hashlib.sha256()
    blocks = []
    while block := stream.read(_BLOCK_SIZE):
        total.update(block)
        blocks.append(hashlib.sha256(block).digest())
    stream.seek(0)
    return total.hexdigest(), tuple(blocks)


class _CheckedInput(io.RawIOBase):
    """Check a complete block before returning any part, even with coarse timestamps."""

    def __init__(self, stream: BinaryIO, identity: tuple[int, ...], result: Result, blocks: tuple[bytes, ...]):
        self._stream = stream
        self._identity = identity
        self._result = result
        self._blocks = blocks
        self._remaining = memoryview(b"")

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._stream.tell() - len(self._remaining)

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        # Legacy score documents may require a fresh parse from the start.
        if offset != 0 or whence != os.SEEK_SET:
            raise io.UnsupportedOperation("Only a full rewind is supported.")
        self._remaining = memoryview(b"")
        return self._stream.seek(0)

    def readinto(self, buffer: Any) -> int:
        if not self._remaining:
            index = self._stream.tell() // _BLOCK_SIZE
            block = self._stream.read(_BLOCK_SIZE)
            if _fingerprint(os.fstat(self._stream.fileno())) != self._identity:
                raise TableError("The verified table has changed.", self._result)
            if not block and self._stream.tell() == self._identity[2]:
                return 0
            if not block or index >= len(self._blocks) or hashlib.sha256(block).digest() != self._blocks[index]:
                raise TableError("The verified table has changed.", self._result)
            self._remaining = memoryview(block)
        count = min(len(buffer), len(self._remaining))
        buffer[:count] = self._remaining[:count]
        self._remaining = self._remaining[count:]
        return count


class _TableStreams:
    """Close paused readers before removing the files for one block."""

    def __init__(self) -> None:
        self._active: WeakSet[Generator[Result, None, None]] = WeakSet()
        self._closed = False

    def track(self, rows: Generator[Result, None, None]) -> Generator[Result, None, None]:
        if not self._closed:
            self._active.add(rows)
            try:
                yield from rows
            finally:
                self._active.discard(rows)
        # Closing a paused reader must not look like a complete selection.
        if self._closed:
            raise RuntimeError("Consume rows in their original GenomeTables block.")

    def close(self) -> None:
        self._closed = True
        with ExitStack() as stack:
            for rows in self._active:
                stack.callback(rows.close)
            self._active.clear()


def _jsonl_count(stream: io.BufferedReader) -> int:
    """Count records in blocks, including a final line without a newline."""
    count = 0
    partial = False
    while chunk := stream.read(_BLOCK_SIZE):
        count += chunk.count(b"\n")
        partial = not chunk.endswith(b"\n")
    return count + int(partial)


class EvidenceTable:
    """Re-iterable within a GenomeTables context. Each row is an evidence dictionary.

    result is the original operation response, including scope, limitations and any
    interactive preview. For scores, metadata holds the full export's provenance
    and settings without the row array. len(table) counts the complete selection.
    Each pass returns fresh dictionaries. Editing a row leaves later reads intact.
    """

    def __init__(
        self, result: Result, path: Path, receipt: Result, *, score: bool, streams: _TableStreams | None = None,
    ):
        self._streams = streams if streams is not None else _TableStreams()
        self.result = result
        self.metadata: Result = {}
        self._path = path
        self._score = score
        with _open_table(path, result) as stream:
            self._identity = _fingerprint(os.fstat(stream.fileno()))
            self._digest, blocks = _contents(stream)
            if self._identity[2] != receipt.get("size_bytes") or self._digest != receipt.get("sha256"):
                raise TableError("Evidence bytes disagree with the export receipt.", result)
            reader = _CheckedInput(stream, self._identity, result, blocks)
            with io.BufferedReader(reader, _BLOCK_SIZE) as checked:
                if score:
                    try:
                        self.metadata, self._framed = review_file.inspect(checked)
                        self._count = self.metadata["score_terms"]["total"]
                    except ValueError as error:
                        raise TableError("Invalid or incomplete score review.", result) from error
                else:
                    self._count = _jsonl_count(checked)
            if self._count != receipt.get("row_count") or _fingerprint(os.fstat(stream.fileno())) != self._identity:
                raise TableError("Evidence changed or the row count disagrees with its receipt.", result)

    def __len__(self) -> int:
        return self._count

    def __iter__(self) -> Generator[Result, None, None]:
        return self._streams.track(self._read_rows())

    def _read_rows(self) -> Generator[Result, None, None]:
        with _open_table(self._path, self.result) as stream:
            digest, blocks = _contents(stream)
            if _fingerprint(os.fstat(stream.fileno())) != self._identity or digest != self._digest:
                raise TableError("The verified table has changed.", self.result)
            reader = _CheckedInput(stream, self._identity, self.result, blocks)
            with io.BufferedReader(reader, _BLOCK_SIZE) as checked:
                if self._score:
                    yield from review_file.read(checked, self._framed)
                else:
                    for number, line in enumerate(checked, 1):
                        try:
                            row = json.loads(line)
                        except ValueError as error:
                            raise TableError(f"Invalid JSON on evidence row {number}.", self.result) from error
                        if not isinstance(row, dict):
                            raise TableError(f"Expected an object on evidence row {number}.", self.result)
                        yield row


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Integral) and not isinstance(value, bool):
        value = int(value)
    if not isinstance(value, (str, int, float)) or any(c in str(value) for c in "\t\r\n\0"):
        raise ValueError("Site cells must be single-line TSV scalars or None.")
    return str(value)


def _frame_rows(frame: pd.DataFrame, columns: Mapping[str, str] | None) -> Iterator[Mapping[str, Any]]:
    """Stream a pandas site table without materializing or upcasting whole records."""
    import pandas as pd

    names = list(frame.columns)
    if not names or not all(isinstance(k, str) and k for k in names) or not frame.columns.is_unique:
        raise ValueError("Supply unique nonempty string site column names.")
    if columns is None:
        coordinates = {"#CHROM", "POS"} if names[:2] == ["#CHROM", "POS"] else {"chrom", "pos", "end"}
    else:
        coordinates = {columns[k] for k in ("chrom", "pos", "end") if k in columns}
    # itertuples converts some low-precision NumPy floats to Python floats.
    # Once widened, a rounded coordinate can look like an exact integer.
    for name, dtype in zip(names, frame.dtypes, strict=True):
        if name not in coordinates:
            continue
        if isinstance(dtype, pd.CategoricalDtype):
            dtype = dtype.categories.dtype
        if isinstance(dtype, pd.SparseDtype):
            dtype = dtype.subtype
        if dtype.kind == "f" and getattr(dtype, "itemsize", 0) < 8:
            raise ValueError("Read site coordinates as text, integers or float64 from the original source.")
    for cells in frame.itertuples(index=False, name=None):
        row = {}
        for name, value in zip(names, cells, strict=True):
            if not pd.api.types.is_scalar(value):
                raise ValueError("Site cells must be single-line TSV scalars or None.")
            if pd.isna(value):
                value = None
            elif name in coordinates and isinstance(value, float):
                if not value.is_integer():
                    raise ValueError("Site coordinates must be whole numbers.")
                value = int(value)
            row[name] = value
        yield row


def _site_rows(
    rows: SiteRows, columns: Mapping[str, str] | None, *, allow_empty: bool = False,
) -> Iterator[list[str]]:
    # A DataFrame instance implies that pandas is already loaded. Regular site
    # iterators must work even when pandas is not installed.
    pandas = sys.modules.get("pandas")
    if pandas is not None and isinstance(rows, pandas.DataFrame):
        rows = _frame_rows(rows, columns)
    names: list[str] = []
    for row in rows:
        if not isinstance(row, Mapping) or not row:
            raise ValueError("Each site must be a nonempty mapping.")
        if not names:
            names = list(row)
            if not all(isinstance(k, str) and k for k in names):
                raise ValueError("Site column names must be nonempty strings.")
            if names[0].startswith("##"):
                raise ValueError("The first site column cannot start with a metadata marker.")
            yield list(map(_cell, names))
        if row.keys() != set(names):
            raise ValueError("Each site must have the same columns.")
        cells = [_cell(row[k]) for k in names]
        if cells[0].startswith("#"):
            raise ValueError("The first site field cannot start with a comment marker.")
        yield cells
    if not names and not allow_empty:
        raise ValueError("Provide at least one site.")


def _write_sites(path: Path, rows: SiteRows, columns: Mapping[str, str] | None) -> None:
    with path.open("x", encoding="utf-8", newline="") as stream:
        os.fchmod(stream.fileno(), 0o600)
        for cells in _site_rows(rows, columns):
            stream.write("\t".join(cells) + "\n")


def _local(name: str, params: Result) -> Result:
    from .analysis import analyze

    return analyze([(name, params)])[0]


class GenomeTables:
    """Read complete tables on a single approved genome. Use as a synchronous context manager.

    Pass operation parameters as keyword arguments. For local use, verification of
    the immutable index is shared inside this block. Approval is checked on every call.
    A host callback requires the same writable workspace on both sides (default cwd).
    Use only a trusted local workspace. Temporary files are removed on context exit.
    """

    def __init__(self, call: Callable[[str, Result], Result] | None = None, *, workspace: File | None = None):
        self._call = call if call is not None else _local
        self._workspace = workspace if workspace is not None or call is None else Path.cwd()
        self._stack = ExitStack()
        self._folder: Path | None = None
        self.agi_snapshot_id: str | None = None
        self._queries: WeakKeyDictionary[EvidenceTable, tuple[str, str, str] | None] = WeakKeyDictionary()

    def __enter__(self) -> Self:
        if self._folder is not None:
            raise RuntimeError("GenomeTables is already open.")
        with ExitStack() as stack:
            if self._call is _local:
                from .active_genome_index.read_scope import single_snapshot_batch

                stack.enter_context(single_snapshot_batch())
            path = stack.enter_context(TemporaryDirectory(prefix="genomi-", dir=self._workspace))
            self._folder = Path(path).absolute()
            self._stack = stack.pop_all()
        self.agi_snapshot_id = None
        self._streams = _TableStreams()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._folder = None
        self._queries.clear()
        self._stack.callback(self._streams.close)
        self._stack.close()

    def _directory(self) -> Path:
        if self._folder is None:
            raise RuntimeError("Use GenomeTables inside a with block.")
        return Path(self._stack.enter_context(TemporaryDirectory(dir=self._folder)))

    def join_sites(
        self, sites: File | SiteRows, *, genome_build: str, **params: Any,
    ) -> EvidenceTable:
        """Join mappings, a pandas DataFrame, TSV or eight-column VCF to sample records.

        Use one-based chrom, pos and optional end, ref and alt or a columns mapping.
        In-memory rows use TSV text cells. Frame indexes are ignored and missing
        cells become empty. All overlaps, repeated sites and misses are kept
        by default. The JSONL export stays on disk.
        """
        folder = self._directory()
        if isinstance(sites, (str, os.PathLike)):
            path = Path(sites).expanduser().absolute()
        else:
            path = folder / "sites.tsv"
            _write_sites(path, sites, params.get("columns"))
        return self._read("active_genome_index.join_sites", "joined_sites_export", folder,
                          dict(params, sites=str(path), genome_build=genome_build))

    def query_matches(self, **params: Any) -> EvidenceTable:
        """Read all selected ClinVar matches, retaining release and filter scope.

        Use the parameters of clinvar.query_matches, e.g.
        matches = genome.query_matches(genes=["APOE"], info_fields=["RS", "ORIGIN"])
        for match in matches:
            print(match["clinvar"]["info"], match["sample_call"])

        info_fields selects case-sensitive tags from the sites-only source,
        replacing the default subset. Absent tags have no key. Values retain
        flags and unsplit lists. Match criteria and record count are unchanged.
        """
        from ._match_calls import match_scope

        table = self._read("clinvar.query_matches", "match_records_export", self._directory(), params)
        self._queries[table] = match_scope(table.result)
        return table

    def match_calls(self, matches: EvidenceTable, *, fields: Sequence[str] = ()) -> Generator[Result, None, None]:
        """Stream one flat row per ClinVar match in this block, including repeats.

        matches = genome.query_matches(genes=["APOE"])
        frame = pd.DataFrame.from_records(genome.match_calls(matches, fields=["AD", "FT"]))

        For a single-sample VCF or gVCF, match_number links to the original
        table. chrom, pos, ref and alt describe the native matched allele.
        gt and filter are the stored GT and FILTER. record_alt preserves the
        full ALT order for GT and depths. Requested format_* values retain
        dots and omitted trailing values (""). Absent keys give None.
        """
        from ._match_calls import match_rows
        from .active_genome_index.base_calls import field_names

        if self._folder is None:
            raise RuntimeError("Use GenomeTables inside a with block.")
        if not isinstance(matches, EvidenceTable) or matches not in self._queries:
            raise ValueError("Supply the table returned by query_matches in this GenomeTables block.")
        scope = self._queries[matches]
        if scope is None:
            raise TableError("Match calls need the query's registered genome, build and snapshot.", matches.result)
        rows = match_rows(self, matches, scope, field_names(fields))
        return self._streams.track(rows)

    def check_score_overlap(self, pgs_id: str, **params: Any) -> EvidenceTable:
        """Stream the selected score terms and retain QC and provenance in table.metadata."""
        return self._read("prs.check_score_overlap", "score_terms_export", self._directory(),
                          dict(params, pgs_id=pgs_id), score=True)

    def _read(self, name: str, key: str, folder: Path, params: Result, *, score: bool = False) -> EvidenceTable:
        if {"output", "cursor", "offset"} & params.keys():
            raise ValueError("Table reads manage their own complete export.")
        path = folder / ("review.json" if score else "rows.jsonl")
        result = self._call(name, dict(params, output=str(path)))
        if result.get("error") or not isinstance(result.get(key), dict):
            raise TableError(str(result.get("error") or "No completed export."), result)
        if path.is_symlink() or not path.is_file():
            raise TableError("The operation did not publish a local file in the shared workspace.", result)
        table = EvidenceTable(result, path, result[key], score=score, streams=self._streams)
        snapshot = (table.metadata if score else result).get("agi_snapshot_id")
        if not isinstance(snapshot, str) or not snapshot or (
            self.agi_snapshot_id and snapshot != self.agi_snapshot_id
        ):
            raise TableError("A table must identify the same registered genome snapshot.", result)
        self.agi_snapshot_id = snapshot
        return table
