"""Materialize typed evidence without projecting CNV or SV records as small calls."""

from __future__ import annotations

import json
import re
import sqlite3

from .._agi_schema import _RECORD_COLUMNS, _INSERT_RECORDS
from ..agi_info import merge_info_blocks
from ..filtering import is_passing_call
from ..intervals import covering_sql
from ..reference_quality import uses_sequencing_blocks
from ..vcf import parse_sample
from .multi_alignment import iter_depth_tiles
from .multi_plan import record_role
from .text_io import open_genomic_binary


def initialize(db):
    db.executescript("""
        create table agi_members(member integer primary key, role text, format text, digest text unique,
            evidence_count integer, is_primary integer);
        create table agi_events(member integer, chrom text, pos integer, end integer,
            event_type text, observation text, masks_reference integer);
        create table agi_depth(member integer, chrom text, pos integer, end integer, depth integer);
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
            chrom, pos, end, kind, payload, masks, info = _event(fields, role)
            db.execute("insert into agi_events values (?,?,?,?,?,?,?)",
                       (m.ordinal, chrom, pos, end, kind, payload, masks))
            if masks:
                start_delta = int(info.get("CIPOS", "0").split(",")[0])
                end_delta = int(info.get("CIEND", "0").split(",")[-1])
                db.execute("insert into agi_masks values (?,?,?,'overlapping_variant')",
                           (chrom, max(1, pos + min(start_delta, 0)), end + max(end_delta, 0)))
            count += 1
    return count


def _discordance(a, b):
    if not a or not b:
        return 0
    return int(sorted(json.loads(a)) != sorted(json.loads(b)))


def include_calls(db, part):
    """Keep original supplemental rows. Project only independent, compatible calls."""
    db.commit()
    part.reader.attach_to(db, "incoming")
    try:
        member = part.member.ordinal
        delta = merge_info_blocks(db, "incoming")
        cols = list(_RECORD_COLUMNS)
        cols[cols.index("info")] = "case when typeof(info)='integer' then info+? else info end"
        db.execute(f"insert into agi_supplement select ?, {','.join(cols)} from incoming.records", (member, delta))
        db.create_function("discordant_calls", 2, _discordance)
        # Different spellings of the same chromosome must agree. Never merge
        # incomparable reference-block GQ policies into the base track.
        db.execute("""create temp table incoming_sites as
            select rowid as id,case when chrom like 'chr%' then substr(chrom,4) else chrom end as c,
            pos,end,record_kind,observed_alleles,is_variant from agi_supplement where member=?""", (member,))
        db.execute("""create temp table anchor_hits as
            select s.id,r.rowid as original,s.c,s.pos,r.record_kind,s.observed_alleles as incoming,r.observed_alleles
            from incoming_sites s cross join records r indexed by records_region_idx
            where r.chrom in (s.c,'chr'||s.c) and r.pos=s.pos""")
        db.execute("""insert into agi_masks select distinct c,pos,pos,'conflicting_calls' from anchor_hits
                      where discordant_calls(incoming,observed_alleles)""")
        db.execute("""create temp table excluded(id integer primary key)""")
        db.execute("insert or ignore into excluded select id from anchor_hits")
        db.execute(f"""create temp table interior_hits as
            select s.id,s.c,s.pos,s.is_variant,s.record_kind,r.record_kind as existing
            from incoming_sites s cross join records r indexed by records_span_idx
            where r.chrom in (s.c,'chr'||s.c) and {covering_sql('s.pos')}""")
        db.execute("""insert into agi_masks select distinct c,pos,pos,'conflicting_calls' from interior_hits
            where is_variant=1 and existing='reference_block'""")
        db.execute("insert or ignore into excluded select id from interior_hits")
        # A second reference track cannot fill gaps across a different
        # provider's variant, no-call or reference span.
        with part.reader.connect() as other:
            same_policy = uses_sequencing_blocks(db) == uses_sequencing_blocks(other)
        db.execute("""insert or ignore into excluded select s.id from incoming_sites s
            where s.record_kind='reference_block' and (? or exists (
                select 1 from records r indexed by records_region_idx
                where r.chrom in (s.c,'chr'||s.c) and r.pos between s.pos and s.end))""", (not same_policy,))
        db.execute("""insert into agi_masks select distinct s.c,s.pos,s.end,'overlapping_variant'
            from incoming_sites s where s.record_kind in ('no_call','array_no_call')""")
        cols = list(_RECORD_COLUMNS)
        cols[cols.index("offset")] = "-rowid"
        db.execute(f"""{_INSERT_RECORDS} select {','.join(cols)} from agi_supplement
            where member=? and rowid not in (select id from excluded)""", (member,))
        db.executescript("""
            drop table incoming_sites;
            drop table anchor_hits;
            drop table interior_hits;
            drop table excluded;
        """)
        db.commit()
    finally:
        db.execute("detach database incoming")


def write_tracks(db: sqlite3.Connection, items, parts):
    initialize(db)
    members = []
    for part in parts[1:]:
        include_calls(db, part)
    if len(parts) > 1:
        db.execute("""update records set filter='GenomiConflict' where rowid in (
            select r.rowid from agi_masks m cross join records r indexed by records_region_idx
            where m.reason='conflicting_calls' and r.chrom in (m.chrom,'chr'||m.chrom)
            and r.pos=m.pos and r.record_kind!='reference_block')""")
        db.execute("""insert or replace into stats select 'total_records',count(*) from records""")
        for name, predicate in (("variant_records","is_variant=1"),("reference_records","record_kind='reference_block'"),
                                ("no_call_records","record_kind in ('array_no_call','no_call')"),
                                ("pass_records","filter in ('PASS','.')"),("fail_records","filter not in ('PASS','.')")):
            db.execute(f"insert or replace into stats select ?,count(*) from records where {predicate}", (name,))
    for item in items:
        part = next((p for p in parts if p.member is item), None)
        count = 0
        if part:
            count = int(part.reader.summary()["stats"]["total_records"])
            if item.mixed:
                count += events(db, item)
            if part.alignment:
                db.executemany("insert into agi_depth values (?,?,?,?,?)", (
                    (item.ordinal, chrom.removeprefix("chr"), start, end, depth)
                    for chrom, start, end, depth in iter_depth_tiles(part.alignment)
                ))
        elif item.role in {"structural", "copy_number"}:
            count = events(db, item)
        primary = item is parts[0].member
        db.execute("insert into agi_members values (?,?,?,?,?,?)",
                   (item.ordinal, item.role, item.detection.source_format, item.digest, count, int(primary)))
        members.append(dict(member=item.ordinal, role=item.role, source_format=item.detection.source_format,
                            record_count=count, primary=primary))
    db.executescript("""
        create index agi_events_region on agi_events(chrom,pos,end);
        create index agi_depth_region on agi_depth(chrom,pos,end);
        create index agi_masks_region on agi_masks(chrom,pos,end);
        create index agi_supplement_region on agi_supplement(chrom,pos,end);
    """)
    return members
