"""Read bounded evidence from an approved multi-file snapshot only."""

from __future__ import annotations

import json

from ..coordinates import chromosome_aliases
from .agi_info import InfoReader
from .depth_storage import depth_rows
from .vcf import parse_sample


def tracks(db, chrom=None, start=None, end=None, *, limit=100):
    tables = {row[0] for row in db.execute(
        "select name from sqlite_master where type='table' and name in ('agi_members','agi_depth_blocks')"
    )}
    from .read_capture import summaries, regions
    from . import genome_tracks
    if not tables:
        return {}
    data = {key: json.loads(value) for key, value in db.execute(
        "select key, value from metadata where key in ('members','identity_check')"
    )}
    if chrom is None:
        if reports := genome_tracks.summaries(db):
            data['genome_tracks'] = reports
        if panels := summaries(db):
            data["read_panels"] = panels
        return data
    if not start or start < 1 or end < start or not 1 <= limit <= 5000:
        raise ValueError("invalid_evidence_interval")
    if panels := regions(db, chrom, start, end, limit):
        data["read_panels"] = panels
    if tracks := genome_tracks.regions(db, chrom, start, end, limit):
        data["genome_tracks"] = tracks
    names = chromosome_aliases(chrom)
    args = (*names, end, start, limit + 1)
    where = f"where chrom in ({','.join('?' for _ in names)}) and pos<=? and end>=? order by pos,member limit ?"
    aliases = {m["member"]: m["shared_depth_member"] for m in data.get("members", ()) if "shared_depth_member" in m}
    decoder = InfoReader(db)
    for key, query in (
        ("structural_observations", "select * from agi_events "),
        ("alignment_depth", None),
        ("supplemental_calls", "select member,chrom,pos,end,ref,alt,genotype,depth,genotype_quality,filter,info from agi_supplement "),
    ):
        if query and "agi_members" not in tables:
            continue
        rows = []
        records = depth_rows(db, chrom, start, end, aliases=aliases) if query is None else db.execute(query + where, args)
        for row in records:
            if len(rows) >= limit:
                data.setdefault("truncated", []).append(key)
                break
            item = dict(row)
            if key == "structural_observations":
                item = describe_event(item)
            elif key == "supplemental_calls":
                item["info"] = decoder(item["info"])
            rows.append(item)
        if rows:
            data[key] = rows
    return data


def describe_event(item):
    raw = json.loads(item.pop("observation"))
    sample = parse_sample(raw["format"], raw["sample"])
    item.update({k: raw[k] for k in ("id", "ref", "alt", "filter")})
    item["metrics"] = {k: sample[k] for k in ("CN", "GT", "FT", "GQ", "QS") if k in sample}
    item["event_info"] = {k: v for field in raw["info"].split(";") if "=" in field
                          for k, v in [field.split("=", 1)]
                          if k in {"CIPOS", "CIEND", "MATEID", "EVENT", "SVLEN", "CN"}}
    if "IMPRECISE" in raw["info"].split(";"):
        item["event_info"]["IMPRECISE"] = True
    return item
