"""Stream aligned reads into bounded, name-free, assembly-local observations."""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import zlib

from isal import isal_zlib
import numpy as np
import pysam

from .. import genome_tracks as tracks
from ..alignment import resolve_aligner_binary
from ..alignment_reference import open_alignment
from ..import_space import check_workspace, remaining, SpaceLimit

try:
    from .. import _genome_runs as engine
except ImportError:
    engine = None

_TILE = 1 << 22
_BUFFER = 128 << 10
_READ = 4 << 20
_OPTIONS = (
    "-x",
    "sr",
    "-k21",
    "-w40",
    "-I8G",
    "-K12m",
    "-t4",
    "--secondary=no",
    "--eqx",
    "-a",
)


def method():
    if not engine:
        return "missing_projection_engine"
    return "minimap2_sr" if resolve_aligner_binary("minimap2") else "missing_aligner"


def compatible_alignment(report):
    """A full retained track is readable even if this installation cannot build one."""
    if report.get("member") != 0 or report.get("method") != "provided_alignment":
        return False
    state = report.get("state")
    return state == "observed" or (state == "missing_projection_engine" and engine is None)


def _sam_batches(stream):
    # Discard only the SAM header. Do not treat read names as private metadata.
    line = stream.readline()
    while line.startswith((b"@SQ\t", b"@RG\t", b"@PG\t", b"@HD\t", b"@CO\t")):
        line = stream.readline()
    while line:
        batch = line + stream.read(_READ)
        if not batch.endswith(b"\n"):
            batch += stream.readline(16 << 20)
        if not batch.endswith(b"\n"):
            raise ValueError("incomplete_projection_stream")
        yield batch
        line = stream.readline()


def _stored_batches(source):
    batch = bytearray()
    # A checked lower bound lets sorted BAM/CRAM retire older tiles immediately.
    order = {name: i for i, name in enumerate(source.references)}
    previous = (-1, -1)
    for read in source:
        if read.reference_id >= 0 and read.reference_start >= 0:
            position = (read.reference_id, read.reference_start)
            if position < previous:
                raise ValueError("unsorted_alignment_projection")
            previous = position
        batch.extend(read.to_string().encode())
        batch.append(10)
        if len(batch) >= _READ:
            yield bytes(batch), order, previous
            batch.clear()
    if batch:
        yield bytes(batch), order, previous


@contextmanager
def _batches(reference, paths, alignment):
    if alignment:
        with open_alignment(alignment, reference) as stream:
            yield _stored_batches(stream)
        return
    binary = resolve_aligner_binary("minimap2")
    cmd = [binary, *_OPTIONS, str(reference), *map(str, paths)]
    with subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as process:
        try:
            yield _sam_batches(process.stdout)
            if process.wait():
                raise ValueError("projection_aligner_failed")
        finally:
            if process.poll() is None:
                process.kill()


class Spool:
    """Compress independent frames; release one tile before writing its index blocks."""

    def __init__(self, root):
        self.root = root
        self.files = {}
        self.buffers = defaultdict(bytearray)
        self.allowance = 0
        self.total = 0
        self.sizes = Counter()
        self.serial = 0

    def add(self, key, data):
        self.buffers[key].extend(data)
        self.total += len(data)
        if len(self.buffers[key]) >= _BUFFER:
            self.flush(key)
        if self.total > 192 << 20:
            for k in list(self.buffers):
                self.flush(k)

    def flush(self, key):
        raw = self.buffers.pop(key, None)
        if not raw:
            return
        self.total -= len(raw)
        blob = isal_zlib.compress(raw, level=2)
        frame = struct.pack("<II", len(raw), len(blob)) + blob
        if len(frame) > self.allowance:
            self.allowance = remaining(64 << 20)
            free = os.statvfs(self.root)
            available = free.f_bavail * free.f_frsize
            self.allowance = min(self.allowance, available - (512 << 20))
            if self.allowance < len(frame):
                raise SpaceLimit(max(0, self.allowance), len(frame), available)
        self.allowance -= len(frame)
        if key not in self.files:
            self.files[key] = self.root / str(self.serial)
            self.serial += 1
        with self.files[key].open("ab") as f:
            f.write(frame)
        self.sizes[key] += len(frame)

    def reduce(self, key, ref):
        self.flush(key)
        path = self.files[key]
        matrix = np.zeros((tracks.CHANNELS, len(ref)), dtype=np.uint8)
        with path.open("rb") as f:
            while header := f.read(8):
                size, n = struct.unpack("<II", header)
                if not 0 < size <= 128 << 20 or n > 2 * size + 256:
                    raise ValueError("invalid_projection_frame")
                payload = f.read(n)
                raw = tracks._inflate(payload, size)
                if len(payload) != n or len(raw) != size:
                    raise ValueError("incomplete_projection_tile")
                engine.accumulate(raw, ref, matrix)
            if f.tell() != self.sizes[key]:
                raise ValueError("missing_projection_frame")
        path.unlink()
        return matrix


def _blocks(db, member, spool, fasta, report, keys=None):
    if keys is None:
        keys = set(spool.buffers) | set(spool.files)
    if not keys:
        return
    for key in keys:
        spool.flush(key)
    check_workspace(db)
    for chrom, tile in sorted(keys):
        start = tile * _TILE
        ref = fasta.fetch(chrom, start, start + _TILE).upper().encode()
        matrix = spool.reduce((chrom, tile), ref)
        del spool.files[chrom, tile]
        del spool.sizes[chrom, tile]
        step = tracks.BLOCK
        for j in range(0, len(ref), step):
            counts = matrix[:, j : j + step]
            if not counts.any():
                continue
            report["covered_positions"] += int(
                np.count_nonzero(np.any(counts[:10], axis=0))
            )
            report["saturated_positions"] += int(
                np.count_nonzero(np.any(counts == 255, axis=0))
            )
            report["block_count"] += 1
            db.execute(
                "insert into agi_genome_blocks values(?,?,?,?,?)",
                tracks.encode(
                    member,
                    chrom.removeprefix("chr"),
                    start + j + 1,
                    ref[j : j + step],
                    counts,
                ),
            )
        if report["block_count"] % 512 < 64:
            check_workspace(db)


def _collect(db, member, report, reference, folder, paths, alignment, expected):
    # Keep the first two examples per hash bucket and exception class.
    quotas = bytearray([2]) * (65536 * 10)
    quotas[3] = 127
    counters = Counter()
    with (
        pysam.FastaFile(str(reference)) as fasta,
        tempfile.TemporaryDirectory(dir=folder) as tmp,
    ):
        sizes = dict(zip(fasta.references, fasta.lengths, strict=True))
        if len({name.removeprefix("chr") for name in sizes}) != len(sizes):
            raise ValueError("ambiguous_projection_reference")
        if not alignment and sum(sizes.values()) >= 8_000_000_000:
            raise ValueError("projection_reference_too_large")
        spool = Spool(Path(tmp))
        with _batches(reference, paths, alignment) as batches:
            for batch in batches:
                if alignment:
                    batch, order, watermark = batch
                bins, examples, stats = engine.pack(batch, sizes, quotas)
                counters.update(dict(zip(tracks.REASONS, stats, strict=True)))
                for chrom, tile, runs in bins:
                    spool.add((chrom, tile), runs)
                if alignment:
                    completed = {
                        key
                        for key in set(spool.files) | set(spool.buffers)
                        if (order[key[0]], (key[1] + 1) * _TILE) < watermark
                    }
                    if completed:
                        _blocks(db, member, spool, fasta, report, completed)
                        spool.allowance = 0
                for reason, name, loc, *fields in examples:
                    data = zlib.compress(
                        json.dumps(fields, separators=(",", ":")).encode(), 1
                    )
                    if len(data) + report["example_bytes"] > tracks.MAX_EXAMPLES:
                        continue
                    chrom = "*" if reason == 3 else name.removeprefix("chr")
                    db.execute(
                        "insert into agi_genome_examples values(?,?,?,?,?)",
                        (member, chrom, loc, tracks.REASONS[reason], data),
                    )
                    report["example_bytes"] += len(data)
                    report["exceptional_examples"] += 1
        if expected is not None and counters["primary_reads"] != expected * 2:
            raise ValueError("incomplete_projection_read_count")
        report.update(counters)
        if not alignment:
            report["parameters"] = list(_OPTIONS)
            report["aligner_version"] = subprocess.check_output(
                [resolve_aligner_binary("minimap2"), "--version"], text=True
            ).strip()
        _blocks(db, member, spool, fasta, report)


def project(
    db, member, reference, folder, *, paths=None, alignment=None, expected=None
):
    tracks.initialize(db)
    check_workspace(db)
    mode = "provided_alignment" if alignment else method()
    state = (
        "missing_reference"
        if not reference
        else "missing_projection_engine"
        if not engine
        else "missing_aligner"
        if mode == "missing_aligner"
        else "observed"
    )
    report = dict(
        state=state,
        method=mode,
        covered_positions=0,
        block_count=0,
        exceptional_examples=0,
        example_bytes=0,
        saturated_positions=0,
        unit="primary_read",
        min_mapping_quality=20,
        min_base_quality=20,
        channel_ceiling=255,
    )
    if state == "observed":
        _collect(db, member, report, reference, folder, paths, alignment, expected)
    db.execute(
        "insert into agi_genome_tracks values(?,?)",
        (member, json.dumps(report, sort_keys=True)),
    )
    check_workspace(db)


def project_members(db, items, parts, reference, folder):
    from ..read_capture import summaries
    from .targeted import mates

    counts = {p["member"]: p["read_pair_count"] for p in summaries(db)}
    for item in items:
        if item.role not in ("reads_1", "alignment"):
            continue
        part = next((p for p in parts if p.member is item), None)
        if part and part.alignment:
            if item.shared_depth_member is None:
                project(
                    db, item.ordinal, part.reference, folder, alignment=part.alignment
                )
        elif item.role == "reads_1" and not item.read_comparison:
            paths, _ = mates(item, items, item.read_panel.parent)
            project(
                db,
                item.ordinal,
                reference,
                folder,
                paths=paths,
                expected=counts[item.ordinal],
            )
