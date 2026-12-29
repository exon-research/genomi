"""Check the stored evidence, including tracks outside the main call table."""

from __future__ import annotations

import json
import sqlite3

from .agi_info import InfoReader
from .agi_phase import read_phase_ranges
from .depth_storage import _unpack
from .evidence_counts import retained_counts_valid
from .source_intake.extension import _unpack_fingerprint
from .source_intake.genome_bundle import UNVERIFIED_GENOME_CALL
from .track_validation import validate_contigs, validate_tracks


def _counts(db, table):
    decoder = InfoReader(db)
    for row in db.execute(f"select info from {table} where typeof(info) = 'integer'"):
        decoder(row[0])
    return dict(db.execute(f"select record_kind,count(*) from {table} group by record_kind"))


def _depth(db, members):
    previous = {}
    runs = 0
    for member, chrom, start, end, payload in db.execute(
        "select member,chrom,pos,end,payload from agi_depth_blocks order by member,chrom,end"
    ):
        if member not in members or start <= previous.get((member, chrom), 0):
            raise ValueError("invalid_agi_depth_block")
        previous[(member, chrom)] = end
        runs += len(_unpack(member, chrom, start, end, payload))
    return runs


def _check_projected_calls(db):
    """Negative offsets select both the original observation and its phase namespace."""
    # Supplemental rows may be omitted on overlap. Each projected call must
    # still point to its own original row, even for members without a retained
    # phase declaration. The merged filter may have changed on a later append.
    if db.execute("""
        select 1 from records r left join agi_supplement s on s.rowid = -r.offset
        where r.offset < 0 and (s.rowid is null or
            s.member=(select member from agi_members where is_primary) or
            (r.chrom,r.pos,r.end,r.ref,r.alt,r.sample_index,r.format,r.sample,r.genotype)
            is not (s.chrom,s.pos,s.end,s.ref,s.alt,s.sample_index,s.format,s.sample,s.genotype))
        limit 1
    """).fetchone() or db.execute("""
        select 1 from records where offset < 0 group by offset having count(*) > 1 limit 1
    """).fetchone():
        raise ValueError("invalid_supplement_offset")


def _group(db, tables, digests):
    members = list(db.execute("select member,digest,evidence_count,is_primary from agi_members order by member"))
    ids = {row[0] for row in members}
    if sorted(row[1] for row in members) != sorted(digests) or sum(row[3] for row in members) != 1:
        raise ValueError("index_membership_mismatch")
    events, supplements = {}, {}
    for member, left, right, observation in db.execute("select member,pos,end,observation from agi_events"):
        if member not in ids or left < 1 or right < left or not isinstance(json.loads(observation), dict):
            raise ValueError("invalid_structural_observation")
        events[member] = events.get(member, 0) + 1
    spans = {member: (lo, hi) for lo, hi, member, _ in read_phase_ranges(db)}
    primary_id = next(member for member, _, _, primary in members if primary)
    for member, count, lo, hi in db.execute(
        "select member,count(*),min(rowid),max(rowid) from agi_supplement group by member"
    ):
        if member not in ids or lo < 1:
            raise ValueError("index_membership_mismatch")
        # Primary observations always live in records, except withheld
        # .genome no-calls displaced by an independent member on append.
        if member == primary_id and (member in spans or db.execute("""
            select 1 from agi_supplement s join agi_members m using(member)
            where s.member=? and (m.role is not 'genome' or m.format is not 'genome'
                or s.record_kind is not 'no_call' or s.filter is not ?
                or s.is_variant is not 0 or s.offset<0 or s.genotype glob '*[0-9]*') limit 1
        """, (member, UNVERIFIED_GENOME_CALL)).fetchone()):
            raise ValueError("index_membership_mismatch")
        if member in spans and (spans[member] != (lo, hi) or count != hi - lo + 1):
            raise ValueError("invalid_phase_ranges")
        supplements[member] = count
    if spans.keys() - supplements.keys():
        raise ValueError("invalid_phase_ranges")
    _check_projected_calls(db)
    primary = db.execute("select count(*) from records where offset>=0").fetchone()[0]
    for member, _, count, is_primary in members:
        actual = events.get(member, 0) + (primary if is_primary else 0) + supplements.get(member, 0)
        if count == actual:
            continue
        # Logical input rows may have been merged into a smaller number of
        # reference intervals. Count the maximum shrinkage per track.
        if is_primary:
            capacity = db.execute("""select coalesce(sum(end-pos),0) from records
                where offset>=0 and record_kind='reference_block'""").fetchone()[0]
        else:
            capacity = db.execute("""select coalesce(sum(end-pos),0) from agi_supplement
                where member=? and record_kind='reference_block'""", (member,)).fetchone()[0]
        if not actual <= count <= actual + capacity:
            raise ValueError("member_count_mismatch")
    if "agi_member_identity" in tables:
        for member, contigs, data in db.execute("select member,contigs,fingerprint from agi_member_identity"):
            validate_contigs(json.loads(contigs))
            if member not in ids:
                raise ValueError("invalid_member_identity")
            _unpack_fingerprint(data)
    masks = dict(db.execute("select reason,count(*) from agi_masks group by reason"))
    return {"structural_observations": sum(events.values()), "supplemental_records": _counts(db, "agi_supplement"),
            "masks": masks, "alignment_depth_runs": _depth(db, ids) if "agi_depth_blocks" in tables else 0}


def verify_evidence(db: sqlite3.Connection, digests):
    if [r[0] for r in db.execute("pragma integrity_check")] != ["ok"]:
        raise ValueError("agi_database_integrity_failed")
    tables = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
    validate_tracks(db, tables)
    from .read_capture import validate
    validate(db, tables)
    from . import genome_tracks
    genome_tracks.validate(db, tables)
    calls = _counts(db, "records")
    if not retained_counts_valid(db, counts=calls):
        raise ValueError("record_count_mismatch")
    if "agi_members" not in tables and db.execute("select 1 from records where offset < 0 limit 1").fetchone():
        raise ValueError("invalid_supplement_offset")
    tracks = _group(db, tables, digests) if "agi_members" in tables else {}
    if "agi_depth_blocks" in tables and "agi_members" not in tables:
        tracks["alignment_depth_runs"] = _depth(db, {0})
    return {"integrity": "verified", "record_counts": calls, "original_count": len(digests), **tracks}
