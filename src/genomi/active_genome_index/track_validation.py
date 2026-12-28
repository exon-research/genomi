"""Cross-check AGI track descriptors against retained observations and read signatures."""

from __future__ import annotations

import json
import re

from .source_intake.read_identity import same_reads


def _count(value):
    return type(value) is int and value >= 0


def validate_contigs(contigs):
    if not isinstance(contigs, dict):
        raise ValueError("invalid_contig_dictionary")
    for name, value in contigs.items():
        if (not name or not isinstance(value, list) or len(value) != 2 or not _count(value[0])
                or not value[0] or not isinstance(value[1], str)
                or (value[1] and not re.fullmatch(r"[a-fA-F0-9]{32}", value[1]))):
            raise ValueError("invalid_contig_dictionary")


def _signatures(data, members):
    signatures = data.get("agi_read_signatures", {})
    if not isinstance(signatures, dict):
        raise ValueError("invalid_read_signature")
    eligible = {str(i) for i, m in members.items() if m["role"] in {"alignment", "reads_1"}}
    for key, signature in signatures.items():
        if (key not in eligible or not isinstance(signature, dict)
                or not _count(signature.get("count")) or not isinstance(signature.get("digest"), str)
                or not re.fullmatch("[a-f0-9]{128}", signature["digest"])):
            raise ValueError("invalid_read_signature")
        if "alignment" in signature:
            if (signature.keys() != {"count", "digest", "alignment", "other_primary_count"}
                    or not isinstance(signature["alignment"], str)
                    or not re.fullmatch("[a-f0-9]{64}", signature["alignment"])
                    or not _count(signature["other_primary_count"])):
                raise ValueError("invalid_alignment_signature")
        elif signature.keys() != {"count", "digest"} or "read_comparison" not in members[int(key)]:
            raise ValueError("invalid_read_signature")
    for i, member in members.items():
        current = signatures.get(str(i), {})
        if "shared_depth_member" in member:
            alias = member["shared_depth_member"]
            if (not _count(alias) or alias == i or alias not in members
                    or "shared_depth_member" in members[alias] or not current.get("alignment")
                    or current != signatures.get(str(alias))):
                raise ValueError("invalid_shared_depth_member")
        if "read_comparison" in member:
            record = member["read_comparison"]
            if (member["role"] != "reads_1" or not isinstance(record, dict)
                    or record.keys() != {"relationship", "member", "compared_read_count"}
                    or not _count(record["member"]) or record["member"] == i
                    or not _count(record["compared_read_count"]) or not record["compared_read_count"]
                    or record["compared_read_count"] != current.get("count")):
                raise ValueError("invalid_read_comparison")
            other = signatures.get(str(record["member"]), {})
            if record["relationship"] == "same_reads":
                if not same_reads(current, other):
                    raise ValueError("invalid_read_comparison")
            elif (record["relationship"] != "verified_subset" or not other.get("alignment")
                  or current["count"] > other.get("count", 0)):
                raise ValueError("invalid_read_comparison")


def _reference_policy(db, ranges):
    if not isinstance(ranges, list):
        raise ValueError("invalid_reference_policy")
    previous = 0
    for span in ranges:
        if (not isinstance(span, list) or len(span) != 2 or not all(_count(v) for v in span)
                or not previous < span[0] <= span[1]):
            raise ValueError("invalid_reference_policy")
        row = db.execute("""select min(member),max(member),count(*),max(record_kind='reference_block')
            from agi_supplement where rowid between ? and ?""", span).fetchone()
        if row[0] != row[1] or row[2] != span[1] - span[0] + 1 or not row[3]:
            raise ValueError("invalid_reference_policy")
        previous = span[1]


def validate_tracks(db, tables):
    data = {key: json.loads(value) for key, value in db.execute(
        """select key,value from metadata where key in
            ('members','agi_read_signatures','agi_alternate_block_ranges','agi_phase_ranges',
             'agi_alignment_contigs','agi_alignment_sample','source_format')"""
    )}
    if "agi_alignment_contigs" in data:
        validate_contigs(data["agi_alignment_contigs"])
    if "agi_alignment_sample" in data and not isinstance(data["agi_alignment_sample"], str):
        raise ValueError("invalid_alignment_sample")
    if "agi_members" not in tables:
        if "members" in data or "agi_alternate_block_ranges" in data or "agi_phase_ranges" in data:
            raise ValueError("index_membership_mismatch")
        members = {0: {"role": "alignment"}} if data.get("source_format") in {"fastq", "cram", "bam"} else {}
        _signatures(data, members)
        return

    rows = data.get("members")
    if not isinstance(rows, list):
        raise ValueError("missing_member_metadata")
    members = {}
    for item in rows:
        if (not isinstance(item, dict) or not _count(item.get("member")) or item["member"] in members
                or not _count(item.get("record_count")) or type(item.get("primary")) is not bool
                or item.keys() - {"member", "role", "source_format", "record_count", "primary",
                                  "shared_depth_member", "read_comparison"}):
            raise ValueError("invalid_member_metadata")
        members[item["member"]] = item
    actual = list(db.execute("select member,role,format,evidence_count,is_primary from agi_members"))
    if len(actual) != len(members):
        raise ValueError("index_membership_mismatch")
    for key, role, fmt, count, primary in actual:
        item = members.get(key, {})
        if ((role, fmt, count, primary) != (item.get("role"), item.get("source_format"),
                                            item.get("record_count"), item.get("primary"))):
            raise ValueError("index_membership_mismatch")
    _signatures(data, members)
    _reference_policy(db, data.get("agi_alternate_block_ranges", []))
    if "agi_member_identity" in tables:
        if db.execute("select member from agi_members except select member from agi_member_identity").fetchone():
            raise ValueError("missing_member_identity")
    if "agi_original_filters" in tables:
        if db.execute("""select 1 from agi_original_filters f left join records r on r.rowid=f.record_id
                where r.rowid is null or r.filter!='GenomiConflict' limit 1""").fetchone():
            raise ValueError("invalid_original_filters")
