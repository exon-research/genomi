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
import json
import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack
from numbers import Integral
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Self

__all__ = ["EvidenceTable", "GenomeTables", "TableError"]

Result = dict[str, Any]
File = str | os.PathLike[str]


class TableError(ValueError):
    """The operation failed or did not produce an intact table on the selected snapshot."""

    def __init__(self, message: str, result: Result):
        super().__init__(message)
        self.result = result


def _fingerprint(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class EvidenceTable:
    """Re-iterable within a GenomeTables context. Each row is an evidence dictionary.

    result is the original operation response, including scope, limitations and any
    interactive preview. For scores, metadata holds the full export's provenance
    and settings without the row array. len(table) counts the complete selection.
    """

    def __init__(self, result: Result, path: Path, receipt: Result, *, score: bool):
        self.result = result
        self.metadata: Result = {}
        self._path = path
        self._rows: list[Result] | None = None
        with path.open("rb") as stream:
            self._identity = _fingerprint(os.fstat(stream.fileno()))
            self._digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if self._identity[2] != receipt.get("size_bytes") or self._digest != receipt.get("sha256"):
                raise TableError("Evidence bytes disagree with the export receipt.", result)
            stream.seek(0)
            if score:
                self.metadata = json.load(stream)
                self._rows = self.metadata["score_terms"].pop("rows")
                self._count = len(self._rows)
                if self._count != self.metadata["score_terms"]["total"]:
                    raise TableError("Incomplete score terms.", result)
            else:
                self._count = sum(chunk.count(b"\n") for chunk in iter(lambda: stream.read(1024 * 1024), b""))
            if self._count != receipt.get("row_count") or _fingerprint(os.fstat(stream.fileno())) != self._identity:
                raise TableError("Evidence changed or the row count disagrees with its receipt.", result)

    def __len__(self) -> int:
        return self._count

    def __iter__(self) -> Iterator[Result]:
        with self._path.open("rb") as stream:
            if (_fingerprint(os.fstat(stream.fileno())) != self._identity
                    or hashlib.file_digest(stream, "sha256").hexdigest() != self._digest):
                raise TableError("The verified table has changed.", self.result)
            stream.seek(0)
            if self._rows is not None:
                yield from self._rows
            else:
                for line in stream:
                    yield json.loads(line)


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Integral) and not isinstance(value, bool):
        value = int(value)
    if not isinstance(value, (str, int, float)) or any(c in str(value) for c in "\t\r\n\0"):
        raise ValueError("Site cells must be single-line TSV scalars or None.")
    return str(value)


def _site_rows(rows: Iterable[Mapping[str, Any]], *, allow_empty: bool = False) -> Iterator[list[str]]:
    names: list[str] = []
    for row in rows:
        if not isinstance(row, Mapping) or not row:
            raise ValueError("Each site must be a nonempty mapping.")
        if not names:
            names = list(row)
            if not all(isinstance(k, str) and k for k in names):
                raise ValueError("Site column names must be nonempty strings.")
            yield list(map(_cell, names))
        if row.keys() != set(names):
            raise ValueError("Each site must have the same columns.")
        cells = [_cell(row[k]) for k in names]
        if cells[0].startswith("#"):
            raise ValueError("The first site field cannot start with a comment marker.")
        yield cells
    if not names and not allow_empty:
        raise ValueError("Provide at least one site.")


def _write_sites(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    with path.open("x", encoding="utf-8", newline="") as stream:
        os.fchmod(stream.fileno(), 0o600)
        for cells in _site_rows(rows):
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
        return self

    def __exit__(self, *exc: Any) -> None:
        self._folder = None
        self._stack.close()

    def _directory(self) -> Path:
        if self._folder is None:
            raise RuntimeError("Use GenomeTables inside a with block.")
        return Path(self._stack.enter_context(TemporaryDirectory(dir=self._folder)))

    def join_sites(
        self, sites: File | Iterable[Mapping[str, Any]], *, genome_build: str, **params: Any,
    ) -> EvidenceTable:
        """Join an iterable of mappings, TSV or eight-column VCF to sample records.

        Use one-based chrom, pos and optional end, ref and alt or a columns mapping.
        In-memory rows use TSV text cells (None becomes empty). Repeats, misses and
        all overlapping observations are preserved by default. JSONL stays on disk.
        """
        folder = self._directory()
        if isinstance(sites, (str, os.PathLike)):
            path = Path(sites).expanduser().absolute()
        else:
            path = folder / "sites.tsv"
            _write_sites(path, sites)
        return self._read("active_genome_index.join_sites", "joined_sites_export", folder,
                          dict(params, sites=str(path), genome_build=genome_build))

    def query_matches(self, **params: Any) -> EvidenceTable:
        """Read all selected ClinVar match records, retaining release and filter scope."""
        return self._read("clinvar.query_matches", "match_records_export", self._directory(), params)

    def check_score_overlap(self, pgs_id: str, **params: Any) -> EvidenceTable:
        """Load the complete selected score term review in memory, including QC and provenance."""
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
        table = EvidenceTable(result, path, result[key], score=score)
        snapshot = (table.metadata if score else result).get("agi_snapshot_id")
        if not isinstance(snapshot, str) or not snapshot or (
            self.agi_snapshot_id and snapshot != self.agi_snapshot_id
        ):
            raise TableError("A table must identify the same registered genome snapshot.", result)
        self.agi_snapshot_id = snapshot
        return table
