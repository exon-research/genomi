"""Recover structural evidence from a single callset using only retained fields."""

from __future__ import annotations

from ..agi_info import InfoReader
from .multi_plan import event_role


def stored_events(db):
    decoder = InfoReader(db)
    rows = db.execute("""select rowid,chrom,pos,rsid,ref,alt,qual,filter,info,format,sample from records
        where (alt not in ('.','<NON_REF>','<*>') and (instr(alt,'<') or instr(alt,'[') or instr(alt,']')))
           or instr(':'||format||':',':CN:') or typeof(info)='integer' or instr(info,'SVTYPE=')""")
    for row in rows:
        fields = [str(x) if x is not None else "." for x in row[1:]]
        fields[7] = decoder(row[8]) or "."
        if role := event_role(fields):
            yield row[0], fields, role


def retained_role(reader):
    with reader.connect() as db:
        total = db.execute("select count(*) from records").fetchone()[0]
        seen = 0
        structural = False
        for _, _, role in stored_events(db):
            seen += 1
            structural |= role == "structural"
    if not seen or seen != total:
        return "small_calls", bool(seen)
    return ("structural" if structural else "copy_number"), True
