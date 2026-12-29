"""Materialize typed evidence without projecting CNV or SV records as small calls."""

from __future__ import annotations

import json
import re
import sqlite3

from .._agi_schema import _RECORD_COLUMNS, _INSERT_RECORDS, _upsert_metadata
from ..agi_info import merge_info_blocks
from ..agi_phase import PhaseRange, read_phase_ranges
from ..depth_storage import store_depth
from ..filtering import is_passing_call
from ..intervals import covering_sql
from ..record_kinds import UNVERIFIED_GENOME_CALL
from ..reference_quality import block_policy, uses_sequencing_blocks
from ..site_filter_counts import site_filter_counts
from ..vcf import parse_sample
from .extension import store_identity
from .multi_alignment import iter_depth_tiles
from .multi_plan import record_role
from ..text_io import open_genomic_binary


def _identity_tables(db):
    db.executescript("""
        create table if not exists agi_member_identity(member integer primary key, sample_id text,
            pair_key text, contigs text, fingerprint blob);
        create table if not exists agi_original_filters(record_id integer primary key, filter text);
    """)


def initialize(db):
    _identity_tables(db)
    db.executescript("""
        create table agi_members(member integer primary key, role text, format text, digest text unique,
            evidence_count integer, is_primary integer);
        create table agi_events(member integer, chrom text, pos integer, end integer,
            event_type text, observation text, masks_reference integer);
        create table agi_masks(chrom text, pos integer, end integer, reason text);
        create table agi_supplement as select 0 as member, * from records where 0;
    """)


def _event(fields, role):
    chrom, start, name, ref, alt, qual, filt, raw, fmt, sample = fields
    info = dict(x.split("=", 1) for x in raw.split(";") if "=" in x)
    values = parse_sample(fmt, sample)
    event = info.get("SVTYPE", "CNV" if role == "copy_number" else alt.strip("<>"))
    left = int(start)
    right = int(info.get("END", left + len(ref) - 1))
    if left < 1 or right < left:
        raise ValueError("invalid_event_interval")
    gt = values.get("GT", ".")
    alleles = re.split("[|/]", gt)
    abnormal = any(x not in {"0", "."} for x in alleles)
    cn = values.get("CN", info.get("CN"))
    if cn not in (None, "."):
        abnormal |= float(cn) != len(alleles)
    # A copy-number segment with no ALT is a baseline observation,
    # even when the caller emits ./., not a missing SNP genotype.
    neutral = role == "copy_number" and alt == "." and cn not in (None, ".") and not abnormal
    masks = not neutral and (abnormal or "." in alleles or not is_passing_call(filt, values))
    evidence = {"id": name, "ref": ref, "alt": alt, "qual": qual, "filter": filt, "info": raw,
                "format": fmt, "sample": sample}
    return chrom.removeprefix("chr"), left, right, event, json.dumps(evidence), int(masks), info


def _store_event(db, member, fields, role):
    chrom, pos, end, kind, payload, masks, info = _event(fields, role)
    db.execute("insert into agi_events values (?,?,?,?,?,?,?)",
               (member, chrom, pos, end, kind, payload, masks))
    if masks:
        start_delta = int(info.get("CIPOS", "0").split(",")[0])
        end_delta = int(info.get("CIEND", "0").split(",")[-1])
        db.execute("insert into agi_masks values (?,?,?,'overlapping_variant')",
                   (chrom, max(1, pos + min(start_delta, 0)), end + max(end_delta, 0)))


def _restore_events(db, member):
    from .stored_events import stored_events
    db.execute("create temp table structural_rows(id integer primary key)")
    for row_id, fields, role in stored_events(db):
        _store_event(db, member, fields, role)
        db.execute("insert into structural_rows values (?)", (row_id,))
    db.execute("delete from records where rowid in (select id from structural_rows)")
    db.execute("drop table structural_rows")


def events(db, m):
    count = 0
    with open_genomic_binary(m.path, member_name=m.detection.member_name) as stream:
        for raw in stream:
            if raw.startswith(b"#") or not raw.strip():
                continue
            role = record_role(raw)
            if role == "small_calls" and m.mixed:
                continue
            fields = raw.decode().rstrip().split("\t")
            if len(fields) != 10 or role == "small_calls":
                raise ValueError("invalid_structural_record")
            _store_event(db, m.ordinal, fields, role)
            count += 1
    return count


def _discordance(a, b):
    if not a or not b:
        return 0
    return int(sorted(json.loads(a)) != sorted(json.loads(b)))


def _merge_reference_intervals(db, part, span):
    """Apply conflicts at the differing positions, never discard an unrelated flank."""
    if not db.execute("select 1 from incoming_sites where record_kind='reference_block' limit 1").fetchone():
        return
    with part.reader.connect() as other:
        incoming_policy = uses_sequencing_blocks(other)
    policy = block_policy(db)
    if policy.primary != incoming_policy:
        _upsert_metadata(db, "agi_alternate_block_ranges", [*policy.alternate_ranges, span])
    db.execute("""insert into agi_masks select distinct s.c,r.pos,r.pos,'conflicting_calls'
        from incoming_sites s cross join records r indexed by records_region_idx
        where s.record_kind='reference_block' and r.chrom in (s.c,'chr'||s.c)
        and r.pos>s.pos and r.pos<=s.end and r.is_variant=1""")
    # Preserve both complete observations. Readers take the union of
    # coverage, mask discordances and evaluate each block's own QC policy.
    db.execute("""delete from excluded where id in (
        select id from incoming_sites where record_kind='reference_block')""")


def _displace_withheld(db):
    """Keep the original bundle row but give an independent call the projected slot."""
    db.execute("create temp table displaced(id integer primary key)")
    for index, condition in (("records_region_idx", "r.pos between s.pos and s.end"),
                             ("records_span_idx", covering_sql("s.pos"))):
        db.execute(f"""insert or ignore into displaced
            select r.rowid from incoming_sites s cross join records r indexed by {index}
            where not s.withheld and r.chrom in (s.c,'chr'||s.c) and {condition}
            and r.record_kind='no_call' and r.filter=?
            and exists (select 1 from agi_members m where m.role='genome' and (
                (r.offset>=0 and m.is_primary) or (r.offset<0 and m.member=(
                    select member from agi_supplement where rowid=-r.offset))))""", (UNVERIFIED_GENOME_CALL,))
    # Supplements already have their unmodified row. A primary bundle only
    # has the projection, so move it intact outside the incoming phase range.
    db.execute("""insert into agi_supplement
        select (select member from agi_members where is_primary),r.* from records r
        where r.rowid in (select id from displaced) and r.offset>=0""")
    db.execute("delete from records where rowid in (select id from displaced)")
    db.execute("drop table displaced")


def include_calls(db, part) -> PhaseRange | None:
    """Keep original supplemental rows. Project only independent, compatible calls."""
    db.commit()
    part.reader.attach_to(db, "incoming")
    try:
        member = part.member.ordinal
        delta = merge_info_blocks(db, "incoming")
        cols = list(_RECORD_COLUMNS)
        cols[cols.index("info")] = "case when typeof(info)='integer' then info+? else info end"
        # Every inserted row receives the next rowid. Retain the whole member's
        # range, even when only a subset is projected into records.
        prior = db.execute("select coalesce(max(rowid),0) from agi_supplement").fetchone()[0]
        inserted = db.execute(
            f"insert into agi_supplement select ?, {','.join(cols)} from incoming.records", (member, delta)
        )
        if not inserted.rowcount:
            db.commit()
            return None
        if prior < 0 or inserted.lastrowid != prior + inserted.rowcount:
            db.rollback()
            raise ValueError("invalid_phase_ranges")
        span = prior + 1, inserted.lastrowid
        db.create_function("discordant_calls", 2, _discordance)
        # Different spellings of the same chromosome must agree.
        db.execute("""create temp table incoming_sites as
            select rowid as id,case when chrom like 'chr%' then substr(chrom,4) else chrom end as c,
            pos,end,record_kind,observed_alleles,is_variant,
            (? and record_kind='no_call' and filter=?) as withheld
            from agi_supplement where rowid between ? and ?""",
            (part.member.role == "genome", UNVERIFIED_GENOME_CALL, *span))
        if db.execute("select 1 from agi_members where role='genome' and member!=?", (member,)).fetchone():
            _displace_withheld(db)
        db.execute("""create temp table anchor_hits as
            select s.id,r.rowid as original,s.c,s.pos,r.record_kind,s.observed_alleles as incoming,r.observed_alleles,
                   s.is_variant as incoming_variant,r.is_variant as existing_variant,s.record_kind as incoming_kind,s.withheld
            from incoming_sites s cross join records r indexed by records_region_idx
            where r.chrom in (s.c,'chr'||s.c) and r.pos=s.pos""")
        db.execute("""insert into agi_masks select distinct c,pos,pos,'conflicting_calls' from anchor_hits
                      where not withheld and (discordant_calls(incoming,observed_alleles)
                         or (record_kind='reference_block' and incoming_variant=1)
                         or (incoming_kind='reference_block' and existing_variant=1))""")
        db.execute("""create temp table excluded(id integer primary key)""")
        db.execute("insert or ignore into excluded select id from anchor_hits")
        db.execute(f"""create temp table interior_hits as
            select s.id,s.c,s.pos,s.is_variant,s.record_kind,r.record_kind as existing
            from incoming_sites s cross join records r indexed by records_span_idx
            where r.chrom in (s.c,'chr'||s.c) and {covering_sql('s.pos')}""")
        db.execute("""insert into agi_masks select distinct c,pos,pos,'conflicting_calls' from interior_hits
            where is_variant=1 and existing='reference_block'""")
        db.execute("insert or ignore into excluded select id from interior_hits")
        if part.member.role == "genome":
            db.execute("""insert or ignore into excluded
                select s.id from incoming_sites s cross join records r indexed by records_region_idx
                where s.withheld and s.end>s.pos and r.chrom in (s.c,'chr'||s.c)
                and r.pos>s.pos and r.pos<=s.end""")
        _merge_reference_intervals(db, part, span)
        db.execute("""insert into agi_masks select distinct s.c,s.pos,s.end,'overlapping_variant'
            from incoming_sites s where not s.withheld and s.record_kind in ('no_call','array_no_call')""")
        cols = list(_RECORD_COLUMNS)
        cols[cols.index("offset")] = "-rowid"
        db.execute(f"""{_INSERT_RECORDS} select {','.join(cols)} from agi_supplement
            where rowid between ? and ? and rowid not in (select id from excluded)""", span)
        db.executescript("""
            drop table incoming_sites;
            drop table anchor_hits;
            drop table interior_hits;
            drop table excluded;
        """)
        db.commit()
        return (*span, member, part.reader.phase_sources.primary)
    finally:
        db.execute("detach database incoming")


def create_indexes(db):
    db.executescript("""
        create index if not exists agi_events_region on agi_events(chrom,pos,end);
        create index if not exists agi_masks_region on agi_masks(chrom,pos,end);
        create index if not exists agi_supplement_region on agi_supplement(chrom,pos,end);
    """)


def _retain_base(db, base):
    if base and base.grouped:
        _identity_tables(db)
    else:
        initialize(db)
    if base:
        for m in base.members:
            if not base.grouped:
                if m.retained_events:
                    _restore_events(db, m.ordinal)
                db.execute("insert into agi_members values (?,?,?,?,?,?)",
                           (m.ordinal, m.role, m.fmt, m.digest, m.count, int(m.primary)))
            store_identity(db, m)


def _refresh_calls(db):
    db.execute("""insert or ignore into agi_original_filters
        select r.rowid,r.filter from agi_masks m cross join records r indexed by records_region_idx
        where m.reason='conflicting_calls' and r.chrom in (m.chrom,'chr'||m.chrom)
        and r.pos=m.pos and r.record_kind!='reference_block' and r.filter!='GenomiConflict'""")
    db.execute("""update records set filter='GenomiConflict'
                  where rowid in (select record_id from agi_original_filters)""")
    db.execute("""insert or replace into stats select 'total_records',count(*) from records""")
    for name, predicate in (("variant_records","is_variant=1"),("reference_records","record_kind='reference_block'"),
                            ("no_call_records","record_kind in ('array_no_call','no_call')")):
        db.execute(f"insert or replace into stats select ?,count(*) from records where {predicate}", (name,))
    filters = site_filter_counts(db.execute("select filter, count(*) from records group by filter"))
    db.executemany("insert or replace into stats(key, value) values(?, ?)", filters.items())


def write_tracks(db: sqlite3.Connection, items, parts, *, base=None):
    _retain_base(db, base)
    members = list(base.reader.multi_evidence().get("members", [])) if base and base.grouped else []
    if base and not base.grouped:
        members.extend(dict(member=m.ordinal, role=m.role, source_format=m.fmt,
                            record_count=m.count, primary=bool(m.primary)) for m in base.members)
    for item in items:
        part = next((p for p in parts if p.member is item), None)
        count = 0
        if part:
            count = int(part.reader.summary()["stats"]["total_records"])
            if item.mixed:
                count += events(db, item)
            if part.alignment and item.shared_depth_member is None:
                store_depth(db, item.ordinal, iter_depth_tiles(part.alignment, part.reference))
        elif item.role in {"structural", "copy_number"}:
            count = events(db, item)
        if item.read_panel:
            from .targeted import transfer
            transfer(db, item)
        store_identity(db, item)
        primary = not base and item is parts[0].member
        db.execute("insert into agi_members values (?,?,?,?,?,?)",
                   (item.ordinal, item.role, item.detection.source_format, item.digest, count, int(primary)))
        members.append(dict(member=item.ordinal, role=item.role, source_format=item.detection.source_format,
                            record_count=count, primary=primary))
        if item.read_comparison:
            members[-1]["read_comparison"] = item.read_comparison
        if item.shared_depth_member is not None:
            members[-1]["shared_depth_member"] = item.shared_depth_member
    # Projection uses the recorded role of each contributing member.
    supplements = parts if base else parts[1:]
    if supplements:
        ranges = list(read_phase_ranges(db))
        for part in supplements:
            if span := include_calls(db, part):
                ranges.append(span)
        if ranges:
            _upsert_metadata(db, "agi_phase_ranges", ranges)
    if supplements or (base and any(m.retained_events for m in base.members)):
        _refresh_calls(db)
    create_indexes(db)
    return members
