"""Optional portable AGI track. Fragment matching never changes genotype or depth."""

from __future__ import annotations

from collections import Counter
import json
import zlib

from .import_space import check_workspace
from .vcf import parse_region

TABLES = {"agi_read_panels", "agi_read_alleles", "agi_read_pairs"}
_MAX_PAIR = 16384
_MAX_PER_SITE = 128
_MAX_BYTES = 256 << 20


def initialize(db):
    db.execute("""create table if not exists agi_read_panels(
        member integer primary key, mate integer not null, report text not null)""")
    db.execute("""create table if not exists agi_read_alleles(
        member integer, chrom text, pos integer, ref text, alt text, state text,
        reference_pairs integer, alternate_pairs integer, other_pairs integer, ambiguous_pairs integer,
        unique(member,chrom,pos,ref,alt))""")
    db.execute("""create table if not exists agi_read_pairs(
        member integer, chrom text, pos integer, fragment integer, payload blob not null,
        unique(member,chrom,pos,fragment))""")


def available(db):
    return bool(db.execute("select 1 from sqlite_master where type='table' and name='agi_read_panels'").fetchone())


class Capture:
    """Store all counts. Bound the supplementary, name-free sequence examples separately."""
    def __init__(self, db, member):
        initialize(db)
        self.db = db
        self.member = member
        self.fingerprint = {}
        self.repeat = None
        self.sites = Counter()
        self.dropped = self.size = self.fragments = 0

    def retain(self, sites, pair):
        self.fragments += 1
        if not self.fragments % 4096:
            check_workspace()
        data = b"\n".join(pair)
        if len(data) > _MAX_PAIR or self.size >= _MAX_BYTES:
            self.dropped += len(sites)
            return
        packed = zlib.compress(data, 1)
        for chrom, pos in sorted(sites):
            if self.sites[chrom, pos] >= _MAX_PER_SITE or self.size + len(packed) > _MAX_BYTES:
                self.dropped += 1
                continue
            self.db.execute("insert into agi_read_pairs values(?,?,?,?,?)",
                            (self.member, chrom, pos, self.fragments, packed))
            self.sites[chrom, pos] += 1
            self.size += len(packed)

    def finish(self, mate, report, rows, library):
        self.db.executemany("insert into agi_read_alleles values(?,?,?,?,?,?,?,?,?,?)", (
            (self.member, *key, row["state"], row["reference_pairs"], row["alternate_pairs"],
             row["other_pairs"], row["ambiguous_pairs"]) for key, row in rows.items()
        ))
        report.pop("agi_snapshot_id", None)
        report.update(
            library=library, allele_count=len(rows), state_counts=dict(Counter(r["state"] for r in rows.values())),
            repeat=self.repeat.result(), retained_pair_links=sum(self.sites.values()),
            omitted_pair_links=self.dropped, fragment_payload_bytes=self.size,
            max_examples_per_site=_MAX_PER_SITE, max_fragment_payload_bytes=_MAX_BYTES,
        )
        self.db.execute("insert into agi_read_panels values(?,?,?)",
                        (self.member, mate, json.dumps(report, sort_keys=True)))


def summaries(db):
    if not available(db):
        return []
    return [dict(json.loads(raw), member=i, mate=mate)
            for i, mate, raw in db.execute("select member,mate,report from agi_read_panels order by member")]


def alleles(db, targets):
    reports = []
    for panel in summaries(db):
        rows = {}
        for row in db.execute("select * from agi_read_alleles where member=?", (panel["member"],)):
            key = tuple(row[1:5])
            if key in targets:
                rows[key] = dict(zip(("state", "reference_pairs", "alternate_pairs", "other_pairs",
                                      "ambiguous_pairs"), row[5:], strict=True))
        reports.append((panel, rows))
    return reports


def _decode(payload):
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(payload, _MAX_PAIR + 1)
        a, aq, b, bq = raw.decode("ascii").split("\n")
        if (not decoder.eof or decoder.unused_data or len(raw) > _MAX_PAIR
                or not a or not b or len(a) != len(aq) or len(b) != len(bq)
                or not set((a+b).upper()) <= set("ACGTNU.-")
                or any(not 33 <= ord(q) <= 126 for q in aq+bq)):
            raise ValueError
    except (ValueError, TypeError, zlib.error):
        raise ValueError("invalid_retained_fragment") from None
    return {"r1": a, "r1_quality": aq, "r2": b, "r2_quality": bq}


def regional(panel, db, chrom, start, end, limit, allele=None):
    """Only disclose counts for queried anchors and overlapping repeat tracts."""
    chrom = chrom.removeprefix("chr")
    result = {name: panel[name] for name in ("member", "mate", "method", "min_allele_and_boundary_phred")}
    repeat = panel["repeat"]
    if chrom == repeat["chrom"] and start <= repeat["end"] and end >= repeat["pos"]:
        result["repeat"] = repeat
    where = " and ref=? and alt=?" if allele else ""
    sql = ("select chrom,pos,ref,alt,state,reference_pairs,alternate_pairs,other_pairs,ambiguous_pairs "
           "from agi_read_alleles where member=? and chrom=? and pos between ? and ?" + where +
           " order by pos,ref,alt limit ?")
    cursor = db.execute(sql, (panel["member"], chrom, start, start if allele else end, *(allele or ()), limit + 1))
    rows = [dict(zip((col[0] for col in cursor.description), row, strict=True)) for row in cursor]
    if rows:
        result["alleles"] = rows[:limit]
        if len(rows) > limit:
            result["truncated"] = True
    if rows or "repeat" in result:
        return result
    return None


def regions(db, chrom, start, end, limit, allele=None):
    return [r for panel in summaries(db) if (r := regional(panel, db, chrom, start, end, limit, allele))]


def inspect(db, member, region, limit):
    panel = next((p for p in summaries(db) if member in (p["member"], p["mate"])), None)
    if not panel:
        return None
    chrom, start, end = parse_region(region)
    chrom = chrom.removeprefix("chr")
    if end - start >= 1000 or not 1 <= limit <= 500:
        raise ValueError("invalid_alignment_interval")
    key = panel["member"]
    details = regional(panel, db, chrom, start, end, 5000) or {}
    sites = {a["pos"] for a in details.get("alleles", []) if a["state"] in ("observed", "no_informative_pair")}
    repeat = details.get("repeat")
    if repeat and repeat["state"] in ("observed", "no_informative_pair"):
        sites.add(repeat["pos"])
    rows = []
    seen = set()
    for pos in sorted(sites):
        for fragment, payload in db.execute(
            "select fragment,payload from agi_read_pairs where member=? and chrom=? and pos=? order by fragment",
            (key, chrom, pos)):
            if fragment not in seen:
                seen.add(fragment)
                if len(rows) < limit:
                    rows.append(dict(anchor=pos, **_decode(payload)))
    return {"scope": "retained_target_anchors", "coverage_state": "data_returned" if rows else
            ("in_scope_empty" if sites else "out_of_scope_for_input"), "panel": details,
            "panel_examples_capped": bool(panel["omitted_pair_links"]),
            "retained_pairs": len(seen), "examples": rows, "truncated": len(rows) < len(seen)}


def _counts(values, maximum):
    if any(type(n) is not int or n < 0 for n in values) or sum(values) > maximum:
        raise ValueError("invalid_read_counts")


def _check_panel(panel, build):
    from .repeat_windows import _START, _REFERENCE
    from .paired_windows import WIDTH

    total = panel["read_pair_count"]
    if (type(total) is not int or total <= 0 or panel["method"] != "exact_unique_flanks"
            or panel["flank_bases"] != WIDTH or panel["max_examples_per_site"] != _MAX_PER_SITE
            or panel["max_fragment_payload_bytes"] != _MAX_BYTES):
        raise ValueError("invalid_read_panel")
    if (panel["max_allele_bases"] != 30 or panel["min_allele_and_boundary_phred"] != 30
            or type(panel["omitted_pair_links"]) is not int or panel["omitted_pair_links"] < 0):
        raise ValueError("invalid_read_panel")
    library = panel["library"]
    if (library["state"] not in {"installed", "missing"}
            or library["library"] != f"clinvar-{build.lower()}"
            or (library["state"] == "missing" and panel["allele_count"])
            or (library["state"] == "installed" and not library.get("sha256"))
            or library.get("sha256") != panel["panel_key"]["clinvar"]):
        raise ValueError("invalid_read_panel_library")
    identity = panel["identity_check"]
    if identity != {"relationship": "verified_alignment"}:
        if (identity["compared_site_count"] < 100 or identity["heterozygous_site_count"] < 20
                or identity["discordant_site_count"] * 50 > identity["compared_site_count"]):
            raise ValueError("invalid_read_identity")
    repeat = panel["repeat"]
    if (repeat["gene"] != "CFTR" or repeat["chrom"] != "7" or repeat["pos"] != _START[build]
            or repeat["end"] != repeat["pos"] + len(_REFERENCE) - 1
            or repeat["state"] not in {"observed", "no_informative_pair", "reference_unavailable",
                                       "reference_mismatch", "nonunique_flank"}):
        raise ValueError("invalid_repeat_target")
    tracts = repeat["tracts"]
    if bool(tracts) != (repeat["state"] == "observed"):
        raise ValueError("invalid_repeat_observation")
    seen = set()
    counts = [repeat[k] for k in ("low_quality_pairs", "discordant_pairs", "other_pairs")]
    for row in tracts:
        tg, t = row["tg"], row["poly_t"]
        if (type(tg) is not int or type(t) is not int or min(tg, t) < 1 or 2 * tg + t > 128
                or (tg, t) in seen or not row["pairs"]):
            raise ValueError("invalid_repeat_observation")
        seen.add((tg, t))
        counts.append(row["pairs"])
    _counts(counts, total)
    if sum(counts) and repeat["state"] not in {"observed", "no_informative_pair"}:
        raise ValueError("invalid_repeat_observation")
    return repeat


def validate(db, tables):
    try:
        _validate(db, tables)
    except (TypeError, KeyError, AttributeError, IndexError, RecursionError):
        raise ValueError("invalid_read_panel") from None


def _validate(db, tables):
    if not TABLES.intersection(tables):
        return
    if not TABLES <= tables:
        raise ValueError("incomplete_read_tracks")
    if "agi_members" in tables:
        members = dict(db.execute("select member,role from agi_members where format='fastq'"))
    else:
        fmt = json.loads(db.execute("select value from metadata where key='source_format'").fetchone()[0])
        members = {0: "reads_1"} if fmt == "fastq" else {}
    build = json.loads(db.execute("select value from metadata where key='genome_build'").fetchone()[0])
    pairs = dict(db.execute("select member,pair_key from agi_member_identity")) if "agi_member_identity" in tables else {}
    pending = {r[0] for r in db.execute("select member from agi_read_pairs union select member from agi_read_alleles")}
    panels = summaries(db)
    for panel in panels:
        key, mate = panel["member"], panel["mate"]
        pending.discard(key)
        if members.get(key) != "reads_1" or (mate != key and members.get(mate) != "reads_2"):
            raise ValueError("read_panel_membership_mismatch")
        if key != mate and pairs.get(key) != pairs.get(mate):
            raise ValueError("read_panel_mate_mismatch")
        repeat = _check_panel(panel, build)
        sites = Counter()
        if repeat["state"] in ("observed", "no_informative_pair"):
            sites[repeat["chrom"], repeat["pos"]] = 0
        states = Counter()
        for chrom, pos, ref, alt, state, *counts in db.execute(
                "select chrom,pos,ref,alt,state,reference_pairs,alternate_pairs,other_pairs,ambiguous_pairs "
                "from agi_read_alleles where member=?", (key,)):
            if not chrom or pos < 1 or not ref or not alt:
                raise ValueError("invalid_read_target")
            if state in ("observed", "no_informative_pair"):
                sites[chrom, pos] = 0
                _counts(counts, panel["read_pair_count"])
                if bool(sum(counts[:3])) != (state == "observed"):
                    raise ValueError("invalid_read_counts")
            elif (state not in {"nonunique_flank", "reference_mismatch", "incomplete_flanks",
                                "ambiguous_allele_window", "unsupported_allele", "missing_or_ambiguous_contig"}
                  or any(n is not None for n in counts)):
                raise ValueError("invalid_rejected_target")
            states[state] += 1
        n, size = 0, 0
        for chrom, pos, fragment, blob in db.execute(
                "select chrom,pos,fragment,payload from agi_read_pairs where member=?", (key,)):
            if ((chrom, pos) not in sites or not 1 <= fragment <= panel["read_pair_count"]
                    or sites[chrom, pos] >= _MAX_PER_SITE or size + len(blob) > _MAX_BYTES):
                raise ValueError("invalid_fragment_anchor")
            sites[chrom, pos] += 1
            _decode(blob)
            n += 1
            size += len(blob)
        if (states != panel["state_counts"] or sum(states.values()) != panel["allele_count"]
                or n != panel["retained_pair_links"] or size != panel["fragment_payload_bytes"]):
            raise ValueError("read_panel_count_mismatch")
    if pending or not panels:
        raise ValueError("unknown_read_panel")
