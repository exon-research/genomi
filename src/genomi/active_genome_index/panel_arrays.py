"""Build temporary, mmap-compatible arrays from an open panel of authorized samples."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from numbers import Integral
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO

import numpy as np

from .genotype_matrix import GenotypeBatch
from .numeric_format import column_width, decode_numeric, numeric_keys, numeric_size

_SCAN = Callable[[], Iterator[GenotypeBatch]]
_PHASE_CODES = "Pipe 1, slash 0, omitted first separator -1, padding -2."
_AXES = {
    "gt": "records.tsv by samples.tsv by copy. REF 0, ALT indexes 1 and up, missing -1, padding -2.",
    "phase": f"Same axes as gt. {_PHASE_CODES}",
    "called": "Record by sample. Complete GT without a non-reference placeholder.",
    "dosage": "alleles.tsv by samples.tsv. Copies of this ALT, NaN for unresolved GT.",
}


def _requested(matrices: Sequence[str] | None, *, allow_empty: bool) -> frozenset[str]:
    if matrices is None:
        return frozenset(_AXES)
    if not isinstance(matrices, Sequence) or isinstance(
        matrices, (str, bytes, bytearray)
    ):
        raise ValueError("Supply a sequence of matrix names.")
    names = tuple(matrices)
    if (
        (not names and not allow_empty)
        or not all(isinstance(name, str) and name in _AXES for name in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError(
            "Choose one or more distinct matrices from gt, phase, called and dosage."
        )
    return frozenset(names)


@dataclass
class _Layout:
    records: int = 0
    alternatives: int = 0
    copies: int = 1
    largest: int = 0
    widths: dict[str, int] = field(default_factory=dict)

    @property
    def gt_dtype(self):
        return (
            "i1" if self.largest <= 127 else "<i2" if self.largest <= 32767 else "<i4"
        )

    def arrays(self, samples: int):
        shape = (self.records, samples, self.copies)
        yield "gt", self.gt_dtype, shape
        yield "phase", "i1", shape
        yield "called", "?", shape[:2]
        yield "dosage", "<f4", (self.alternatives, samples)
        for key, width in self.widths.items():
            yield f"format.{key}", "<f8", (*shape[:2], width)
            yield f"length.{key}", "<u4", shape[:2]


class _Sink:
    """Reject a write before it would exceed the whole selection's byte cap."""

    def __init__(self, files: _Files, stream: BinaryIO):
        self.files = files
        self.stream = stream
        self.digest = hashlib.sha256()

    def write(self, data: bytes | np.ndarray):
        view = memoryview(data)
        self.files.require(view.nbytes)
        written = self.stream.write(view)
        if written != view.nbytes:
            raise OSError("Incomplete panel write.")
        self.files.remaining -= written
        self.digest.update(view)
        return written

    def tell(self):
        return self.stream.tell()


class _Files:
    def __init__(self, directory: Path, limit: int):
        self.directory = directory
        self.remaining = limit
        self.receipts = {}

    def require(self, size: int):
        if size > self.remaining:
            raise ValueError(
                "Panel arrays exceed max_bytes. Narrow the selection or use batches()."
            )

    @contextmanager
    def file(self, name: str):
        path = self.directory / name
        with path.open("xb") as f:
            os.fchmod(f.fileno(), 0o600)
            writer = _Sink(self, f)
            yield writer
            size = writer.tell()
        if size != path.stat().st_size:
            raise OSError("Incomplete panel file.")
        self.receipts[name] = {"bytes": size, "sha256": writer.digest.hexdigest()}


def _metadata(
    files: _Files, samples: tuple[str, ...], scan: _SCAN, keys: tuple[str, ...]
) -> _Layout:
    layout = _Layout(widths=dict.fromkeys(keys, 1))
    with files.file("samples.tsv") as table:
        table.write(b"column\tsample\n")
        for i, sample in enumerate(samples):
            table.write(f"{i}\t{sample}\n".encode())
    with (
        files.file("records.tsv") as sites,
        files.file("alleles.tsv") as alleles,
        files.file("format.tsv") as fields,
    ):
        sites.write(b"record\tchrom\tpos\tid\tref\talt\tqual\tfilter\tinfo\tformat\n")
        alleles.write(b"row\trecord\talt_index\talt\n")
        # Only records with extra FORMAT evidence, keyed by zero-based record.
        fields.write(
            ("record\t" + "\t".join(map(str, range(len(samples)))) + "\n").encode()
        )
        for batch in scan():
            if keys:
                # Reject oversized requests before allocating any sample field tables.
                files.require(numeric_size(len(keys) * len(batch.pos) * len(samples)))
                for key, raw in batch.fields(*keys).items():
                    layout.widths[key] = max(layout.widths[key], column_width(raw))
            layout.largest = max(layout.largest, int(batch.gt.max()))
            layout.copies = max(layout.copies, batch.gt.shape[2])
            for i, alt in enumerate(batch.alt):
                record = layout.records
                cells = (
                    str(record),
                    batch.chrom,
                    str(batch.pos[i]),
                    batch.ids[i],
                    batch.ref[i],
                    alt,
                    batch.qual[i],
                    batch.filters[i],
                    batch.info[i],
                    batch.formats[i],
                )
                sites.write(("\t".join(cells) + "\n").encode())
                if batch.formats[i] not in ("GT", "."):
                    fields.write(f"{record}\t{batch._values[i]}\n".encode())
                if alt != ".":
                    for j, token in enumerate(alt.split(","), 1):
                        alleles.write(
                            f"{layout.alternatives}\t{record}\t{j}\t{token}\n".encode()
                        )
                        layout.alternatives += 1
                layout.records += 1
    return layout


def _padded(data: np.ndarray, copies: int):
    if data.shape[2] == copies:
        return data
    return np.pad(
        data, ((0, 0), (0, 0), (0, copies - data.shape[2])), constant_values=-2
    )


def _dosages(batch: GenotypeBatch, called: np.ndarray, out: _Sink) -> None:
    # Keep only one batch of allele counts even when a single record has many ALT entries.
    counts = batch._allele_count - 1

    def write(gt, alt, valid):
        if gt.shape[2] == 2:
            values = (gt[:, :, 0] == alt).astype("<f4")
            values += gt[:, :, 1] == alt
        else:
            values = (gt == np.expand_dims(alt, -1)).sum(axis=2, dtype=np.float32)
        values[~valid] = np.nan
        out.write(values.astype("<f4", copy=False))

    if (counts == 1).all():
        write(batch.gt, 1, called)
        return
    width = len(counts)
    ends = counts.cumsum()
    starts = ends - counts
    for first in range(0, int(ends[-1]), width):
        indices = np.arange(first, min(first + width, int(ends[-1])))
        rows = np.searchsorted(ends, indices, side="right")
        alts = 1 + indices - starts[rows]
        write(batch.gt[rows], alts[:, None], called[rows])


def _matrices(
    files: _Files, layout: _Layout, samples: int, scan: _SCAN, selected: frozenset[str]
) -> None:
    with ExitStack() as stack:
        outputs = {}
        sizes = {}
        for name, dtype, shape in layout.arrays(samples):
            if name in _AXES and name not in selected:
                continue
            f = stack.enter_context(files.file(name + ".npy"))
            np.lib.format.write_array_header_2_0(
                f,
                {"descr": np.dtype(dtype).str, "shape": shape, "fortran_order": False},
            )
            sizes[name] = f.tell() + np.dtype(dtype).itemsize * int(
                np.prod(shape, dtype=object)
            )
            outputs[name] = f
        files.require(sum(sizes.values()) - sum(f.tell() for f in outputs.values()))
        if sum(sizes.values()) > shutil.disk_usage(files.directory).free:
            raise OSError("Insufficient free space for the selected panel arrays.")
        records = alternatives = 0
        for batch in scan():
            records += len(batch.pos)
            alternatives += int(batch._allele_count.sum()) - len(batch.pos)
            if batch.gt.max() > layout.largest or batch.gt.shape[2] > layout.copies:
                raise ValueError("Panel changed between passes.")
            if "gt" in outputs:
                gt = _padded(batch.gt, layout.copies)
                outputs["gt"].write(np.ascontiguousarray(gt, dtype=layout.gt_dtype))
            if "phase" in outputs:
                outputs["phase"].write(
                    np.ascontiguousarray(_padded(batch.phase, layout.copies))
                )
            if "called" in outputs or "dosage" in outputs:
                called = batch.called
                if "called" in outputs:
                    outputs["called"].write(np.ascontiguousarray(called))
                if "dosage" in outputs:
                    _dosages(batch, called, outputs["dosage"])
            if layout.widths:
                for key, raw in batch.fields(*layout.widths).items():
                    numeric = decode_numeric(key, raw, layout.widths[key])
                    outputs[f"format.{key}"].write(numeric.values)
                    outputs[f"length.{key}"].write(numeric.lengths)
                    del numeric
        # A projection may omit every array on one axis (e.g. only dosage).
        if (
            records != layout.records
            or alternatives != layout.alternatives
            or any(f.tell() != sizes[name] for name, f in outputs.items())
        ):
            raise ValueError("Panel dimensions changed between passes.")


@contextmanager
def panel_arrays(
    scan: _SCAN,
    samples: tuple[str, ...],
    workspace: str | os.PathLike[str],
    max_bytes: int,
    selection: dict,
    matrices: Sequence[str] | None,
    numeric_fields: Sequence[str] | None = None,
) -> Iterator[Path]:
    """Keep all rows in scan order. Publish only after both scans and the receipts succeed."""
    if (
        not isinstance(max_bytes, Integral)
        or isinstance(max_bytes, bool)
        or max_bytes < 1
    ):
        raise ValueError("max_bytes must be a positive integer.")
    keys = () if numeric_fields is None else numeric_keys(numeric_fields)
    selected = _requested(matrices, allow_empty=bool(keys))
    axes = {k: description for k, description in _AXES.items() if k in selected}
    if "phase" in selected and "gt" not in selected:
        axes["phase"] = f"records.tsv by samples.tsv by copy. {_PHASE_CODES}"
    with TemporaryDirectory(
        prefix="genomi-", dir=Path(workspace).expanduser().resolve(strict=True)
    ) as root:
        files = _Files(Path(root), int(max_bytes))
        layout = _metadata(files, samples, scan, keys)
        _matrices(files, layout, len(samples), scan, selected)
        receipt = {
            "selection": selection,
            "records": layout.records,
            "samples": len(samples),
            "alleles": layout.alternatives,
            "files": files.receipts,
            "axes": axes,
            "scope": (
                "Zero-based rows and columns. One-based POS. No quality filtering. "
                "format.tsv retains full sample fields for records with additional FORMAT data. "
                "Check FILTER, FT and phase sets. INFO may describe the original cohort."
            ),
        }
        if keys:
            receipt["numeric_fields"] = {
                key: {
                    "values": f"format.{key}.npy",
                    "lengths": f"length.{key}.npy",
                    "width": width,
                }
                for key, width in layout.widths.items()
            }
            receipt["numeric_axes"] = (
                "Values by record, sample, component in original order. Dot and padding are NaN. "
                "Lengths by record and sample count explicit components including dots, zero if omitted. "
                "Interpretation and ordering are defined by the source FORMAT declaration."
            )
        with files.file("manifest.json") as stream:
            stream.write((json.dumps(receipt, indent=2) + "\n").encode())
        yield files.directory
