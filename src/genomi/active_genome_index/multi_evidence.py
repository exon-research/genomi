"""Read bounded evidence from an approved multi-file snapshot only."""

from __future__ import annotations

import json

from ..coordinates import chromosome_aliases
from .agi_info import InfoReader
from .vcf import parse_sample


def tracks(db, chrom=None, start=None, end=None, *, limit=100):
    if not db.execute("select 1 from sqlite_master where type='table' and name='agi_members'").fetchone():
        return {}
    data = {key: json.loads(value) for key, value in db.execute(
        "select key, value from metadata where key in ('members','identity_check')"
    )}
    if chrom is None:
        return data
    if not start or start < 1 or end < start or not 1 <= limit <= 5000:
        raise ValueError("invalid_evidence_interval")
    names = chromosome_aliases(chrom)
    args = (*names, end, start, limit + 1)
    where = f"where chrom in ({','.join('?' for _ in names)}) and pos<=? and end>=? order by pos,member limit ?"
    decoder = InfoReader(db)
    for key, query in (
        ("structural_observations", "select * from agi_events "),
        ("alignment_depth", "select * from agi_depth "),
        ("supplemental_calls", "select member,chrom,pos,end,ref,alt,genotype,depth,genotype_quality,filter,info from agi_supplement "),
    ):
        rows = []
        for row in db.execute(query + where, args):
            if len(rows) >= limit:
                data.setdefault("truncated", []).append(key)
                break
            item = dict(row)
            if key == "structural_observations":
                raw = json.loads(item.pop("observation"))
                sample = parse_sample(raw["format"], raw["sample"])
                item.update({k: raw[k] for k in ("id", "ref", "alt", "filter")})
                item["metrics"] = {k: sample[k] for k in ("CN", "GT", "FT", "GQ", "QS") if k in sample}
                item["event_info"] = {k: v for field in raw["info"].split(";") if "=" in field
                                      for k, v in [field.split("=", 1)]
                                      if k in {"CIPOS", "CIEND", "MATEID", "EVENT", "SVLEN", "CN"}}
            elif key == "supplemental_calls":
                item["info"] = decoder(item["info"])
            else:
                item.update(pos=max(start, item["pos"]), end=min(end, item["end"]))
            rows.append(item)
        if rows:
            data[key] = rows
    return data
