"""One-way conversion of retained evidence. Only current-format AGIs reach readers."""

from __future__ import annotations

from itertools import groupby
import zlib

from ._agi_schema import (
    GROUP_TABLES, _RECORD_COLUMNS, _ROW_ALT, _ROW_END, _ROW_FORMAT, _ROW_INFO, _ROW_POS, _ROW_RSID,
    _create_query_indexes, _reset_schema,
)
from .agi_info import InfoReader, pack_info
from .depth_storage import _unpack, store_depth
from .source_intake import multi_records
from .sample_fields import allele_cardinality, sample_metrics
from .vcf import alt_is_reference_only


class MigrationBlocked(ValueError):
    """A stable reason with no source paths, row data or SQLite diagnostics."""

    def __init__(self, reason: str, *, reimport: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.reimport = reimport


CORE_TABLES = {"metadata", "stats", "records", "source_header_lines"}
_OPTIONAL_GROUP_TABLES = {"agi_member_identity", "agi_original_filters"}


def _columns(db, table):
    return tuple(row[1] for row in db.execute(f'pragma table_info("{table}")'))


def _copy_table(agi, target, table):
    # Only names selected by this module's schema allowlist may enter the SQL.
    # Preserve sparse rowids, including references from original filters and
    # supplemental offsets. Recreating a table from SELECT would renumber them.
    columns = _columns(target, table)
    if not columns or columns != _columns(agi, table):
        raise MigrationBlocked("unsupported_agi_columns")
    names = ",".join(f'"{name}"' for name in ("rowid", *columns))
    target.execute(f'insert into main."{table}"({names}) select {names} from prior."{table}" order by rowid')
    total = target.execute(f'select count(*) from main."{table}"').fetchone()[0]
    if total != agi.execute(f'select count(*) from "{table}"').fetchone()[0]:
        raise MigrationBlocked("agi_row_count_mismatch")
    differences = " or ".join(f'a."{col}" is not b."{col}"' for col in columns)
    mismatch = target.execute(f'''select 1 from main."{table}" a
        left join prior."{table}" b on a.rowid=b.rowid
        where b.rowid is null or {differences} limit 1''').fetchone()
    if mismatch:
        raise MigrationBlocked("agi_row_mismatch")
    return total


def _old_info(value, version):
    if value is None or isinstance(value, str):
        return value
    # Versions 10 and 11 stored an individual zlib stream for a long annotation.
    limit = 1024 * 1024
    if version != 9 and isinstance(value, bytes) and len(value) <= limit:
        stream = zlib.decompressobj()
        try:
            raw = stream.decompress(value, limit + 1)
            if len(raw) <= limit and stream.eof and not stream.unused_data:
                return raw.decode("utf-8")
        except (UnicodeError, zlib.error):
            pass
    raise MigrationBlocked("invalid_agi_annotation", reimport=True)


def _legacy_rows(agi, version):
    if _columns(agi, "records") != _RECORD_COLUMNS:
        raise MigrationBlocked("unsupported_agi_columns")
    for entry in agi.execute("select rowid, * from records order by rowid"):
        row = list(entry[1:])
        row[_ROW_INFO] = _old_info(row[_ROW_INFO], version)
        # Early coalescers retained only the first annotation and sample of
        # adjacent anonymous runs. The extended end cannot recover those fields.
        if (version in (9, 10) and row[_ROW_END] > row[_ROW_POS] and not row[_ROW_RSID]
                and "FT" not in (row[_ROW_FORMAT] or "") and alt_is_reference_only(row[_ROW_ALT])
                and ("LEN" in (row[_ROW_FORMAT] or "") or row[_ROW_INFO] != f"END={row[_ROW_END]}")):
            raise MigrationBlocked("ambiguous_reference_run_annotations", reimport=True)
        yield (entry[0], *row)


def _repack_records(agi, target, version):
    sql = "insert into records(rowid," + ",".join(_RECORD_COLUMNS) + ") values (" + ",".join(
        "?" for _ in range(len(_RECORD_COLUMNS) + 1)
    ) + ")"
    info = 1 + _ROW_INFO
    reader = InfoReader(target)

    def transfer(batch):
        packed = pack_info(target, [row[info] for row in batch])
        target.executemany(sql, (
            (*row[:info], annotation, *row[info + 1:]) for row, annotation in zip(batch, packed, strict=True)
        ))
        stored = target.execute("select rowid,* from records where rowid between ? and ? order by rowid",
                                (batch[0][0], batch[-1][0]))
        for original, row in zip(batch, stored, strict=True):
            if original != (*row[:info], reader(row[info]), *row[info + 1:]):
                raise MigrationBlocked("agi_row_mismatch")

    count = size = 0
    batch = []
    for row in _legacy_rows(agi, version):
        batch.append(row)
        count += 1
        size += len(row[info] or "")
        if len(batch) == 1024 or size >= 1024 * 1024:
            transfer(batch)
            size = 0
            batch.clear()
    if batch:
        transfer(batch)
    return count


def _validate_info(target, table):
    read = InfoReader(target)
    for (value,) in target.execute(f"select info from {table} where typeof(info) not in ('text','null')"):
        read(value)


def _decoded_tracks(target, members):
    ends = {}
    for member, chrom, start, end, payload in target.execute(
        "select member,chrom,pos,end,payload from agi_depth_blocks order by rowid"
    ):
        if member not in members or not chrom or start <= ends.get((member, chrom), 0):
            raise MigrationBlocked("invalid_agi_depth_track", reimport=True)
        ends[member, chrom] = end
        for pos, right, depth in _unpack(member, chrom, start, end, payload):
            yield member, chrom, pos, right, depth


def depth_members(db, tables):
    members = {row[0] for row in db.execute(
        "select member from agi_members where role in ('alignment','reads_1')"
    )}
    if "agi_read_panels" in tables:
        members.difference_update(r[0] for r in db.execute(
            "select p.member from agi_read_panels p join agi_members m using(member) "
            "where m.role='reads_1' and m.evidence_count=0"))
    return members


def _depth_tracks(agi, target, tables):
    members = depth_members(target, tables)
    legacy = "agi_depth" in tables and agi.execute("select 1 from agi_depth limit 1").fetchone()
    if "agi_depth_blocks" in tables:
        if legacy:
            raise MigrationBlocked("ambiguous_agi_depth_tracks")
        store_depth(target, 0, ())
        _copy_table(agi, target, "agi_depth_blocks")
        return sum(1 for _ in _decoded_tracks(target, members))
    if not legacy:
        if members and "agi_depth" not in tables:
            raise MigrationBlocked("missing_agi_depth_track", reimport=True)
        if members:
            store_depth(target, 0, ())
        return 0
    if _columns(agi, "agi_depth") != ("member", "chrom", "pos", "end", "depth"):
        raise MigrationBlocked("unsupported_agi_columns")
    # The previous writer appended coordinate-sorted tracks one member at a
    # time. Two sequential scans avoid a chromosome sort and a second raw copy.
    sql = "select member,chrom,pos,end,depth from agi_depth order by rowid"
    seen = set()
    for member, track in groupby(agi.execute(sql), key=lambda row: row[0]):
        if member not in members or member in seen:
            raise MigrationBlocked("invalid_agi_depth_member", reimport=True)
        seen.add(member)
        store_depth(target, member, (row[1:] for row in track))
    count = 0
    for old, decoded in zip(agi.execute(sql), _decoded_tracks(target, members), strict=True):
        if tuple(old) != decoded:
            raise MigrationBlocked("agi_depth_mismatch")
        count += 1
    return count


def _restore_sample_metrics(agi, target, tables):
    """Recompute derived fields only on the verified copy of an older snapshot.

    Read retained FORMAT columns from the immutable original. Never unpack INFO
    or reopen a source file. Streaming keeps both memory and writes bounded.
    """
    def changes(table):
        for rowid, fmt, sample, alt, dp, gq in agi.execute(
            f"""select rowid,format,sample,alt,depth,genotype_quality from {table}
                where format is not null and sample is not null
                and record_kind not in ('array_call','array_no_call')"""
        ):
            try:
                _, depth, quality = sample_metrics(fmt, sample, allele_count=allele_cardinality(alt))
            except ValueError as error:
                raise MigrationBlocked("invalid_agi_sample_format", reimport=True) from error
            if (dp, gq) != (depth, quality):
                yield depth, quality, rowid

    before = target.total_changes
    for table in ("records", "agi_supplement"):
        if table in tables:
            target.executemany(f"update {table} set depth=?,genotype_quality=? where rowid=?", changes(table))
    return target.total_changes - before


def transfer_evidence(agi, target, agi_path, tables, version):
    """Copy retained tables with the current writer and check every transferred row."""
    _reset_schema(target)
    # WGS indexes can exceed physical RAM. SQLite's temporary sort files are
    # private, and only the new AGI is retained on publication.
    target.execute("pragma temp_store=file")
    target.execute("attach database ? as prior", (agi_path.as_uri() + "?mode=ro&immutable=1",))
    for name in ("metadata", "stats", "source_header_lines"):
        _copy_table(agi, target, name)
    if version >= 12:
        _copy_table(agi, target, "info_blocks")
        count = _copy_table(agi, target, "records")
        _validate_info(target, "records")
    else:
        count = _repack_records(agi, target, version)
    from . import read_capture
    if read_capture.TABLES & tables:
        read_capture.initialize(target)
        for name in sorted(read_capture.TABLES):
            _copy_table(agi, target, name)
    from . import genome_tracks
    if genome_tracks.TABLES & tables:
        genome_tracks.initialize(target)
        for name in sorted(genome_tracks.TABLES):
            _copy_table(agi, target, name)
    tracks = 0
    if "agi_members" in tables:
        multi_records.initialize(target)
        for name in sorted(GROUP_TABLES | _OPTIONAL_GROUP_TABLES):
            if name in tables:
                _copy_table(agi, target, name)
            else:
                # Absent provenance must remain absent. An empty table could
                # imply that a check ran and yielded no identity observations.
                target.execute(f'drop table "{name}"')
        _validate_info(target, "agi_supplement")
        tracks = _depth_tracks(agi, target, tables)
        multi_records.create_indexes(target)
    verified = {"records": count, "depth_runs": tracks}
    if version < 13:
        revised = _restore_sample_metrics(agi, target, tables)
        if revised:
            verified["revised_measurements"] = revised
    _create_query_indexes(target)
    return verified
