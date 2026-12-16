"""Assembly-local per-position observations. These never overwrite genotype calls."""

import json
import zlib

import numpy as np
from isal import isal_zlib

from .vcf import parse_region

TABLES = {"agi_genome_tracks", "agi_genome_blocks", "agi_genome_examples"}
BLOCK = 65536
CHANNELS = 16
REASONS = (
    "primary_reads",
    "aligned_reads",
    "excluded_reads",
    "unmapped",
    "low_mapping_quality",
    "clipped",
    "indel",
    "discordant_pair",
    "supplementary",
    "low_base_quality",
)
MAX_EXAMPLES = 256 << 20


def initialize(db):
    db.execute("""create table if not exists agi_genome_tracks(
        member integer primary key, report text not null)""")
    db.execute("""create table if not exists agi_genome_blocks(
        member integer not null, chrom text not null, pos integer not null, end integer not null,
        payload blob not null, unique(member,chrom,pos))""")
    db.execute("""create table if not exists agi_genome_examples(
        member integer, chrom text, pos integer, reason text, payload blob not null)""")
    db.execute(
        "create index if not exists genome_anchors on agi_genome_examples(member,chrom,pos)"
    )


def summaries(db):
    if not db.execute(
        "select 1 from sqlite_master where type='table' and name='agi_genome_tracks'"
    ).fetchone():
        return []
    reports = [
        dict(json.loads(raw), member=member)
        for member, raw in db.execute(
            "select member,report from agi_genome_tracks order by member"
        )
    ]
    metadata = db.execute(
        "select 1 from sqlite_master where type='table' and name='metadata'"
    ).fetchone()
    if metadata:
        row = db.execute("select value from metadata where key='members'").fetchone()
        members = json.loads(row[0]) if row else []
        for report in reports:
            shared = [
                m["member"]
                for m in members
                if m.get("shared_depth_member") == report["member"]
            ]
            if shared:
                report["shared_members"] = shared
    return reports


def _header(member, chrom, pos, end):
    return json.dumps([member, chrom, pos, end]).encode() + b"\0"


def encode(member, chrom, pos, reference, matrix):
    # Differencing is lossless modulo 256. Avoid storing long runs of near-constant depth.
    end = pos + len(reference) - 1
    encoded = np.diff(matrix, axis=1, prepend=np.zeros((CHANNELS, 1), dtype=np.uint8))
    raw = _header(member, chrom, pos, end) + reference + encoded.tobytes()
    return member, chrom, pos, end, isal_zlib.compress(raw, level=2)


def _inflate(blob, size):
    if not isinstance(blob, bytes) or len(blob) > 2 * size + 256:
        raise ValueError("invalid_genome_payload")
    d = zlib.decompressobj()
    try:
        raw = d.decompress(blob, size + 1)
    except zlib.error:
        raise ValueError("invalid_genome_payload") from None
    if not d.eof or len(raw) > size or d.unused_data:
        raise ValueError("invalid_genome_payload")
    return raw


def decode(member, chrom, pos, end, payload):
    width = end - pos + 1
    if not 1 <= width <= BLOCK or pos < 1 or (pos - 1) % BLOCK:
        raise ValueError("invalid_genome_interval")
    header = _header(member, chrom, pos, end)
    size = len(header) + (CHANNELS + 1) * width
    raw = _inflate(payload, size)
    if len(raw) != size or not raw.startswith(header):
        raise ValueError("invalid_genome_block")
    reference = raw[len(header) : len(header) + width]
    counts = np.frombuffer(raw, np.uint8, offset=len(header) + width).reshape(
        CHANNELS, width
    )
    return reference, np.cumsum(counts, dtype=np.uint8, axis=1)


def _point(pos, ref, vals):
    bases = {}
    for i, b in enumerate("ACGT", 1):
        offset = 0 if b == ref else 2 * i
        if vals[offset] or vals[offset + 1]:
            bases[b] = [vals[offset], vals[offset + 1]]
    return {
        "pos": pos,
        "reference": ref,
        "base_counts_forward_reverse": bases,
        "q20_depth": sum(vals[:10]),
        "q20_to_29_depth": sum(vals[10:12]),
        "low_or_missing_base_quality_or_uncalled": vals[12],
        "insertion_starts": vals[13],
        "deleted_bases": vals[14],
        "low_or_unknown_mapping_quality": vals[15],
        "saturated": 255 in vals,
    }


def regions(db, chrom, start, end, limit, *, member=None):
    chrom = chrom.removeprefix("chr")
    result = []
    for panel in summaries(db):
        key = panel["member"]
        if panel["state"] != "observed" or (member is not None and member != key):
            continue
        points = []
        for row in db.execute(
            "select * from agi_genome_blocks where member=? and chrom=? "
            "and pos between ? and ? order by pos",
            (key, chrom, max(1, start - BLOCK + 1), end),
        ):
            ref, values = decode(*row)
            for loc in range(max(row[2], start), min(row[3], end) + 1):
                offset = loc - row[2]
                vals = values[:, offset].tolist()
                if any(vals):
                    points.append(_point(loc, chr(ref[offset]), vals))
                if len(points) > limit:
                    break
            if len(points) > limit:
                break
        result.append(
            {
                "member": key,
                **(
                    {"shared_members": panel["shared_members"]}
                    if "shared_members" in panel
                    else {}
                ),
                "method": panel["method"],
                "unit": "primary_read",
                "min_mapping_quality": 20,
                "min_base_quality": 20,
                "channel_ceiling": 255,
                "observations": points[:limit],
                "truncated": len(points) > limit,
                "coverage_state": "data_returned" if points else "in_scope_empty",
            }
        )
    return result


def _example(blob):
    flag, mq, cigar, seq, qual = json.loads(_inflate(blob, 16384))
    if not (
        0 <= flag <= 65535
        and 0 <= mq <= 255
        and 0 < len(seq) <= 2048
        and (qual == "*" or len(seq) == len(qual))
        and len(cigar) <= 4096
    ):
        raise ValueError("invalid_genome_example")
    return dict(flag=flag, mapping_quality=mq, cigar=cigar, sequence=seq, quality=qual)


def inspect(db, member, region, limit):
    panel = next(
        (
            p
            for p in summaries(db)
            if (p["member"] == member or member in p.get("shared_members", ()))
            and p["state"] == "observed"
        ),
        None,
    )
    if not panel:
        return None
    if not 1 <= limit <= 500:
        raise ValueError("invalid_alignment_interval")
    if region == "unmapped":
        chrom, start, end = "*", 0, 0
    else:
        chrom, start, end = parse_region(region)
        chrom = chrom.removeprefix("chr")
        if end - start >= 1000:
            raise ValueError("invalid_alignment_interval")
    rows = db.execute(
        "select pos,reason,payload from agi_genome_examples where member=? and chrom=? "
        "and pos between ? and ? order by pos,rowid limit ?",
        (panel["member"], chrom, start, end, limit + 1),
    )
    observations = [
        dict(anchor=loc, reason=reason, **_example(payload))
        for loc, reason, payload in rows
    ]
    return {
        "scope": "exceptional_read_starts",
        "coverage_state": "data_returned" if observations else "in_scope_empty",
        "examples": observations[:limit],
        "truncated": len(observations) > limit,
        "sampling": "bounded_by_reason_and_region",
    }


def validate(db, tables):
    if not TABLES.intersection(tables):
        return
    if not TABLES <= tables:
        raise ValueError("incomplete_genome_tracks")
    members = (
        {
            row[0]
            for row in db.execute(
                "select member from agi_members where role in ('alignment','reads_1')"
            )
        }
        if "agi_members" in tables
        else {0}
    )
    pending = {
        row[0]
        for row in db.execute(
            "select member from agi_genome_blocks union select member from agi_genome_examples"
        )
    }
    panels = summaries(db)
    for panel in panels:
        k = panel["member"]
        pending.discard(k)
        if k not in members:
            raise ValueError("invalid_genome_member")
        covered = blocks = examples = size = 0
        for row in db.execute("select * from agi_genome_blocks where member=?", (k,)):
            _, counts = decode(*row)
            covered += int(np.count_nonzero(np.any(counts[:10], axis=0)))
            blocks += 1
        for chrom, pos, reason, payload in db.execute(
            "select chrom,pos,reason,payload from agi_genome_examples where member=?",
            (k,),
        ):
            if (
                reason not in REASONS[3:]
                or not chrom
                or pos < 0
                or (pos == 0) != (reason == "unmapped")
            ):
                raise ValueError("invalid_genome_example")
            _example(payload)
            examples += 1
            size += len(payload)
        if (
            panel["state"]
            not in (
                "observed",
                "missing_projection_engine",
                "missing_aligner",
                "missing_reference",
            )
            or (panel["state"] != "observed" and (blocks or examples))
            or (covered, blocks, examples)
            != (
                panel["covered_positions"],
                panel["block_count"],
                panel["exceptional_examples"],
            )
            or size > MAX_EXAMPLES
            or size != panel["example_bytes"]
        ):
            raise ValueError("invalid_genome_counts")
    if pending or not panels:
        raise ValueError("invalid_genome_tracks")
