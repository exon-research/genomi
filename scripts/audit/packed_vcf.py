"""Experimental BGZF store for approved public and synthetic audit fixtures.

No application entrypoint. A trusted in-process pin lives only for this audit.
The existing registered reader supplies the authorization and readiness oracle.
"""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import shutil
import sqlite3
import zlib

import numpy as np
import pysam

from genomi.active_genome_index import read_scope
from genomi.active_genome_index._agi_query import read_anchors, read_region
from genomi.active_genome_index._agi_schema import (
    _create_query_indexes, _INSERT_RECORDS, _RECORD_COLUMNS, _ReferenceRunCoalescer,
    _record_row, _reset_schema,
)
from genomi.active_genome_index.canonical import _is_bgzip
from genomi.active_genome_index.coordinate_build import ContigBounds
from genomi.active_genome_index.dosage import dosage_for_variants
from genomi.active_genome_index.intervals import SPAN_INDEX_SQL, covering_sql
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed
from genomi.active_genome_index.record_kinds import RECORD_KIND_REFERENCE_BLOCK
from genomi.active_genome_index.reference_quality import block_policy, sequencing_header
from genomi.active_genome_index.site_calls import classify_site_calls
from genomi.active_genome_index.vcf import parse_record_line, read_header_bgzf
from genomi.coordinates import chromosome_aliases
from genomi.operations.registry.agi_access import open_agi
from genomi.runtime import context
from scripts.audit.indexed_vcf import manifest

PAGE = 512
MAX_ROWS = 50_000
_COLUMNS = {name: i for i, name in enumerate(_RECORD_COLUMNS)}
_INSERT = _INSERT_RECORDS + " values (" + ",".join("?" for _ in _RECORD_COLUMNS) + ")"


def _parse(raw, offset, sample):
    if raw.count(b"\t") != 9:
        raise ValueError("Expected exactly one sample per data line")
    return _record_row(parse_record_line(
        raw.decode(), sample_name=sample, offset=offset, line_length=len(raw),
    ))


def _rows(source, sample, *, eager):
    """Match the single-pass reference-run contract, including merged END."""
    coalescer = _ReferenceRunCoalescer()
    with pysam.BGZFile(str(source), "rb") as handle:
        while True:
            offset = handle.tell()
            raw = handle.readline()
            if not raw:
                if handle.tell() == offset:
                    break
                raise ValueError("Unexpected blank VCF line")
            if raw.startswith(b"#"):
                continue
            if not eager:
                parts = raw.split(b"\t")
                if len(parts) != 10:
                    raise ValueError("Expected exactly one sample per data line")
                # A one-base REF with no possible extent or coalescing can be
                # located without interpreting genotype or annotation fields.
                if len(parts[3]) == 1 and b"END=" not in parts[7] and b"LEN" not in parts[8]:
                    for prior in coalescer.flush():
                        yield _location(prior)
                    pos = int(parts[1])
                    yield parts[0].decode(), pos, pos, parts[2].decode(), offset
                    continue
            row = _parse(raw, offset, sample)
            if row[_COLUMNS["record_kind"]] == RECORD_KIND_REFERENCE_BLOCK:
                yield from map(_location, coalescer.add(row))
            else:
                yield from map(_location, coalescer.flush())
                yield _location(row)
        yield from map(_location, coalescer.flush())


def _location(row):
    return row[0], row[2], row[3], row[4], row[_COLUMNS["offset"]]


def _pack(page):
    # Transpose before delta coding so runs of SNVs and short offset steps compress.
    starts, ends, offsets = np.asarray(page, dtype="<i8").T
    data = np.stack((starts, ends - starts, offsets))
    data[[0, 2], 1:] -= data[[0, 2], :-1]
    # Group low bytes together and high zero bytes together.
    shuffled = data.astype("<i8", copy=False).view("u1").reshape(-1, 8).T
    return zlib.compress(shuffled.tobytes(), level=1)


def _unpack(payload):
    dec = zlib.decompressobj()
    raw = dec.decompress(payload, PAGE * 24 + 1)
    if not dec.eof or dec.unused_data or not raw or len(raw) % 24 or len(raw) > PAGE * 24:
        raise ValueError("Invalid coordinate page")
    plain = np.frombuffer(raw, dtype="u1").reshape(8, -1).T.copy()
    starts, spans, offsets = plain.view("<i8").reshape(3, -1)
    pos = starts.cumsum()
    return pos, pos + spans, offsets.cumsum()


def _registered_rows(reader):
    """Copy the exact grouping of the approved revision, including shard boundaries."""
    with reader.connect() as agi:
        yield from agi.execute(
            "select chrom, pos, end, rsid, offset from records order by offset, sample_index"
        )


def build_directory(source, directory, sample, locations):
    """Index groups of sample-specific spans, independent of tabix semantics."""
    if not _is_bgzip(source) or read_header_bgzf(source).samples != [sample]:
        raise ValueError("Unexpected sample header")
    with closing(sqlite3.connect(directory)) as db, db:
        db.executescript("""
            pragma page_size = 16384;
            create table records(chrom text, pos integer, end integer, payload blob);
            create table ids(name text, voffset integer, primary key(name, voffset)) without rowid;
        """)
        chrom = None
        page = []
        seen = set()
        count = 0

        def flush():
            if page:
                db.execute("insert into records values(?,?,?,?)",
                           (chrom, page[0][0], max(e for _, e, _ in page), _pack(page)))
                page.clear()

        for c, pos, end, ids, offset in locations:
            if c != chrom:
                flush()
                if c in seen:
                    raise ValueError("Contig appears twice")
                chrom = c
                seen.add(c)
                previous = 0
            if pos < 1 or pos < previous or end < pos:
                raise ValueError("Expected sorted, closed VCF coordinates")
            previous = pos
            page.append((pos, end, offset))
            if len(page) == PAGE:
                flush()
            if ids and ids != ".":
                names = set(ids.split(";")) | {ids}
                db.executemany("insert into ids values (?, ?)", ((name, offset) for name in sorted(names)))
            count += 1
        flush()
        if not count:
            raise ValueError("No observations")
        db.execute("create index anchors on records(chrom, pos)")
        db.execute(SPAN_INDEX_SQL)
        return count


def verify_layout(reader, directory):
    """Refuse differences in reference coalescing, sharding or source offsets."""
    def entries(db):
        for chrom, payload in db.execute("select chrom, payload from records order by rowid"):
            starts, ends, offsets = _unpack(payload)
            for pos, end, offset in zip(starts.tolist(), ends.tolist(), offsets.tolist(), strict=True):
                yield chrom, pos, end, offset

    with reader.connect() as agi, closing(sqlite3.connect(directory.as_uri() + "?mode=ro", uri=True)) as db:
        rows = agi.execute("select chrom, pos, end, offset from records order by offset, sample_index")
        for expected, actual in zip(rows, entries(db), strict=True):
            if tuple(expected) != actual:
                raise ValueError("Coordinate or reference-run mismatch with registered revision")


@dataclass(frozen=True)
class _Grant:
    session: tuple
    agi_id: str
    snapshot: str
    artifact: str
    source: str
    build: str


def _grant():
    with context.context_authority_lock():
        return _active_grant()


def _active_grant():
    run = context.active_accessible_agi_record()
    if not run:
        raise PermissionError("No approved active genome")
    revision = context.require_registered_agi_revision(run)
    fields = ("agi_id", "agi_snapshot_id", "agi_artifact_sha256", "source_content_sha256", "genome_build")
    if any(not run.get(k) or run[k] != revision.get(k) for k in fields):
        raise PermissionError("Changed revision")
    scope = context.context_scope()
    session = (context.context_path().resolve(), scope["type"], scope["id"])
    return _Grant(session, *(run[k] for k in fields))


@dataclass(frozen=True)
class Pin:
    grant: _Grant
    sample: str
    files: tuple[Path, Path]
    hashes: tuple[str, str]
    rows: int
    quality_headers: tuple[str, ...]
    bounds: ContigBounds

    @classmethod
    def create(cls, source, root, *, layout="scan"):
        grant = _grant()
        reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="public storage audit")
        reader.for_personal_evidence()
        if (not reader.complete or reader.verified_snapshot_id != grant.snapshot
                or reader.verified_artifact_sha256 != grant.artifact or reader.genome_build != grant.build):
            raise ValueError("Requires a complete approved revision")
        samples = reader.header().samples
        if len(samples) != 1:
            raise ValueError("Requires one sample")
        root = root.resolve()
        root.mkdir(mode=0o700)
        try:
            return cls._build(source, root, reader, grant, samples[0], layout)
        except BaseException:
            shutil.rmtree(root)
            raise

    @classmethod
    def _build(cls, source, root, reader, grant, sample, layout):
        files = root / "calls.vcf.gz", root / "directory.sqlite"
        shutil.copyfile(source, files[0])
        if manifest([files[0]])[0] != grant.source:
            raise ValueError("Copy differs from the approved BGZF input")
        if layout == "registered":
            locations = _registered_rows(reader)
        elif layout in ("scan", "eager"):
            locations = _rows(files[0], sample, eager=layout == "eager")
        else:
            raise ValueError("Unknown coordinate layout")
        with closing(locations):
            count = build_directory(*files, sample, locations)
        verify_layout(reader, files[1])
        for path in files:
            path.chmod(0o400)
        hashes = tuple(manifest(files))
        if hashes[0] != grant.source or _grant() != grant:
            raise PermissionError("Source or authorization changed during scan")
        quality_headers = tuple(line for line in reader.header().meta if sequencing_header(line))
        return cls(grant, sample, files, hashes, count, quality_headers, reader.contig_bounds)

    def check(self):
        if _grant() != self.grant:
            raise PermissionError("Session or revision changed")
        read_scope.check_snapshot(self.grant.snapshot)

    @contextmanager
    def open(self):
        with read_scope.agi_read_scope():
            self.check()
            before = tuple(map(read_scope.fingerprint, self.files))
            if None in before or tuple(manifest(self.files)) != self.hashes:
                raise ValueError("Changed BGZF or directory")
            read_scope.bind_snapshot(self.grant.snapshot)
            source, directory = self.files
            with pysam.BGZFile(str(source), "rb") as bgzf, closing(
                sqlite3.connect(directory.as_uri() + "?mode=ro&immutable=1", uri=True)
            ) as db:
                reader = WindowReader(self, before, bgzf, db)
                try:
                    reader.check()
                    yield reader
                    reader.check()
                finally:
                    reader.clear()


# A directory row covers the first position through the farthest sample END
# of a page. Earlier pages may contain deletions crossing many page boundaries.
_PAGES = f"""
    select rowid from records r indexed by anchors
    where r.chrom=:chrom and r.pos between :lo and :hi
    union all
    select rowid from records r indexed by records_span_idx
    where r.chrom=:chrom and {covering_sql(':lo')}
"""


@dataclass
class WindowReader:
    pin: Pin
    before: tuple
    source: pysam.BGZFile
    directory: sqlite3.Connection
    _db: sqlite3.Connection | None = None
    _intervals: frozenset = frozenset()
    _names: frozenset = frozenset()

    def clear(self):
        if self._db is not None:
            self._db.close()
            self._db = None
        self._intervals = self._names = frozenset()

    def check(self):
        if self.source.closed:
            raise ValueError("Closed audit reader")
        self.pin.check()
        if self.before != tuple(map(read_scope.fingerprint, self.pin.files)):
            raise ValueError("Changed BGZF or directory")
        # A batch can begin after the reader and its staged panel were opened.
        read_scope.bind_snapshot(self.pin.grant.snapshot)

    def _offsets(self, intervals, names):
        hits = {}
        for name in names:
            for (offset,) in self.directory.execute("select voffset from ids where name=?", (name,)):
                hits[offset] = None
                if len(hits) > MAX_ROWS:
                    raise ValueError("Query exceeds audit staging limit")
        pages = {}
        for chrom, lo, hi in intervals:
            if lo > hi:
                continue
            for alias in chromosome_aliases(chrom):
                for (page,) in self.directory.execute(_PAGES, dict(chrom=alias, lo=lo, hi=hi)):
                    pages.setdefault(page, []).append((lo, hi))
        for page, ranges in pages.items():
            payload, = self.directory.execute("select payload from records where rowid=?", (page,)).fetchone()
            starts, ends, offsets = _unpack(payload)
            mask = np.zeros(len(starts), dtype=bool)
            for lo, hi in ranges:
                mask |= (starts <= hi) & (ends >= lo)
            hits.update(zip(offsets[mask].tolist(), ends[mask].tolist(), strict=True))
            if len(hits) > MAX_ROWS:
                raise ValueError("Query exceeds audit staging limit")
        return hits

    def _selected(self, hits):
        size = 0
        for offset in sorted(hits):
            if self.source.tell() != offset:
                self.source.seek(offset)
            raw = self.source.readline()
            size += len(raw)
            if size > 16 * 1024 * 1024:
                raise ValueError("Query exceeds audit byte limit")
            row = _parse(raw, offset, self.pin.sample)
            end = hits[offset]
            if end is not None and row[_COLUMNS["end"]] != end:
                # The coalescer keeps the first raw offset, extending END and INFO.
                if row[_COLUMNS["record_kind"]] != RECORD_KIND_REFERENCE_BLOCK:
                    raise ValueError("Unexpected extent change")
                row = list(row)
                row[_COLUMNS["end"]] = end
                row[_COLUMNS["info"]] = f"END={end}"
            yield row

    @contextmanager
    def _stage(self, intervals, names=()):
        """Apply the production evidence code to the union of relevant observations."""
        self.check()
        # Keep one complete panel of observations, never a filtered answer.
        # The next call may change order, thresholds, limits or operation.
        wanted = frozenset(intervals)
        labels = frozenset(names)
        if self._db is None or not wanted <= self._intervals or not labels <= self._names:
            self.clear()
            hits = self._offsets(wanted, labels)
            db = sqlite3.connect(":memory:")
            try:
                db.row_factory = sqlite3.Row
                _reset_schema(db)
                if self.pin.quality_headers:
                    db.execute("insert into metadata values ('source_format', ?)", ('"vcf"',))
                    db.executemany("insert into source_header_lines values (?, ?)", enumerate(self.pin.quality_headers))
                db.executemany(_INSERT, self._selected(hits))
                _create_query_indexes(db)
            except BaseException:
                db.close()
                raise
            self._db, self._intervals, self._names = db, wanted, labels
        try:
            yield self._db
            self.check()
        except BaseException:
            self.clear()
            raise

    def query_anchors(self, targets, *, limit=50, pass_only=False):
        names = {t for t in targets if isinstance(t, str)}
        points = [(t[0], t[1], t[1]) for t in targets if not isinstance(t, str)]
        with self._stage(points, names) as db:
            return read_anchors(db, targets, limit=limit, pass_only=pass_only)

    def query_regions(self, intervals, *, variants_only=False, pass_only=False, limit=200):
        with self._stage(intervals) as db:
            sequencing_blocks = block_policy(db)
            return [
                read_region(db, c, lo, hi, variants_only=variants_only, pass_only=pass_only,
                            limit=limit, sequencing_blocks=sequencing_blocks)
                for c, lo, hi in intervals
            ]

    @contextmanager
    def _evidence(self, intervals):
        # First load the explicit target spans. A site or a term without REF
        # can also depend on secondary edits inside the actual anchor's REF.
        wanted = {(c, p, end if end < 2**31 else p) for c, p, end in intervals if 0 <= p < 2**31}
        anchors = {(a, p) for c, p, _ in wanted for a in chromosome_aliases(c)}
        with self._stage(wanted) as db:
            extra = {
                (chrom, pos, pos + width - 1)
                for chrom, pos, width in db.execute(
                    "select chrom, pos, length(ref) from records where length(ref) > 1"
                )
                if (chrom, pos) in anchors
            }
        with self._stage(wanted | extra) as db:
            yield db

    def classify_site_calls(self, sites, *, min_depth=10, min_genotype_quality=20):
        with self._evidence((c, p, p) for c, p in sites) as db:
            return classify_site_calls(
                db, sites, bounds=self.pin.bounds, min_depth=min_depth, min_genotype_quality=min_genotype_quality,
            )

    def dosage_for_variants(self, variants, *, skip_ambiguous_palindromic=True):
        intervals = (
            (v["chrom"], int(v["pos"]), int(v["pos"]) + len(v.get("reference_allele") or "N") - 1)
            for v in variants
        )
        with self._evidence(intervals) as db:
            return dosage_for_variants(
                db, variants, bounds=self.pin.bounds, skip_ambiguous_palindromic=skip_ambiguous_palindromic,
            )
