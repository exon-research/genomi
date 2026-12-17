"""Compare sequence-resolved long deletion targets with retained dosage and breakpoints.

An overlapping event is only a signal. Positive depth does not exclude a
heterozygous deletion and this review never supplies a reference genotype.
"""
from __future__ import annotations

from collections import defaultdict

from ._agi_query import read_region
from .depth_storage import depth_rows
from .event_masks import CONFLICT
from .filtering import is_passing_call
from .multi_evidence import describe_event
from .reference_quality import block_policy
from .retained_assessment import MAX_LENGTH

_MAX_SPAN = 100_000
_MAX_EVENTS = 25
_MAX_RECORDS = 512
_AUTOSOMES = {str(i) for i in range(1, 23)}


def is_long_deletion(allele):
    _, pos, ref, alt = allele
    return (pos > 0 and MAX_LENGTH < len(ref) <= _MAX_SPAN
            and len(alt) == 1 and ref.startswith(alt) and set(ref) <= set("ACGT"))


def _events(db, allele):
    """Read grouped events and singleton VCF calls, retaining their distinct origins."""
    chrom, pos, ref, alt = allele
    end = pos + len(ref) - 1
    tables = {r[0] for r in db.execute(
        "select name from sqlite_master where type='table' and name in ('agi_events','records')"
    )}
    events = []
    if "agi_events" in tables:
        rows = db.execute(
            "select * from agi_events where chrom=? and pos<=? and end>=? order by pos,end,member limit ?",
            (chrom, end, pos, _MAX_EVENTS + 1),
        )
        events.extend(describe_event(dict(row)) for row in rows)
    truncated = False
    if "records" in tables and len(events) <= _MAX_EVENTS:
        rows = read_region(db, chrom, pos, end, variants_only=False, pass_only=False,
                           limit=_MAX_RECORDS + 1, sequencing_blocks=block_policy(db))
        truncated = len(rows) > _MAX_RECORDS
        for row in rows[:_MAX_RECORDS]:
            sample, info = row["sample"], row["info"]
            exact = row["pos"] == pos and row["ref"] == ref and row["alt"] == alt
            symbolic = row["alt"] or ""
            if exact:
                kind = "DEL"
            elif "SVTYPE" in info or "CN" in sample or "CN" in info:
                kind = info.get("SVTYPE", "DEL" if symbolic == "<DEL>" else "CNV")
            elif symbolic.startswith("<") and symbolic not in ("<NON_REF>", "<*>"):
                kind = symbolic.strip("<>")
            else:
                continue
            events.append({
                "chrom": chrom, "pos": row["pos"], "end": row["end"],
                "id": row["id"], "ref": row["ref"], "alt": row["alt"],
                "filter": row["filter"], "event_type": kind,
                "metrics": {k: v for k, v in sample.items() if k in ("GT", "FT", "GQ", "CN", "QS")},
                "event_info": {k: v for k, v in info.items() if k in ("CIPOS", "CIEND", "SVLEN", "CN", "IMPRECISE")},
            })
            if len(events) > _MAX_EVENTS:
                break
    return events[:_MAX_EVENTS], truncated or len(events) > _MAX_EVENTS


def _classify(event, chrom, start, end):
    sample, info = event["metrics"], event["event_info"]
    if not is_passing_call(event["filter"], sample):
        return "filtered"
    kind = event["event_type"]
    alleles = sample.get("GT", ".").replace("|", "/").split("/")
    biallelic = "," not in (event["alt"] or "") and set(alleles) <= {"0", "1"}
    deletion = kind == "DEL" and biallelic and "1" in alleles
    cn = str(sample.get("CN", info.get("CN", ".")))
    copies = int(cn) if cn.isdecimal() else None
    # Do not assume diploidy on X, Y, or mitochondrial sequence.
    all_deleted = deletion and set(alleles) == {"1"} and (len(alleles) == 2 or chrom in ("X", "Y"))
    zero = copies == 0 or all_deleted
    reduced = copies is not None and chrom in _AUTOSOMES and copies < 2
    preserved = copies is not None and chrom in _AUTOSOMES and copies >= 2
    if deletion and (preserved or (all_deleted and copies is not None and copies > 0)
                     or (copies == 0 and "0" in alleles)):
        return "discordant_dosage"
    if not (deletion or reduced or zero):
        return "copy_preserved" if preserved else "other"
    left = event["pos"] + int(kind == "DEL")
    if left > start or event["end"] < end:
        return "partial_loss"
    if "IMPRECISE" in info or any(info.get(k, "0,0") not in ("0,0", "0") for k in ("CIPOS", "CIEND")):
        return "uncertain_loss"
    return "zero_copy" if zero else "loss"


def _alignment_depth(db, chrom, start, end):
    """Fragment tracks may omit uncovered bases. Never pool libraries."""
    observations = defaultdict(int)
    for run in depth_rows(db, chrom, start, end):
        observations[run["member"]] += run["end"] - run["pos"] + 1
    return [{"member": member, "covered_bases": count} for member, count in sorted(observations.items())]


def _state(signals, mask, truncated, span, fragments, length):
    full = bool(span and not span["missing_positions"] and not span["saturated_positions"]
                and not span["reference_mismatches"] and span["minimum_depth"] > 0)
    full_fragments = any(track["covered_bases"] == length for track in fragments)
    if (mask == CONFLICT or "discordant_dosage" in signals
            or {"zero_copy", "loss"} <= signals
            or (span and span["reference_mismatches"])
            or ("zero_copy" in signals and (full or full_fragments))
            or (signals & {"loss", "zero_copy"} and "copy_preserved" in signals)):
        return "conflicting_evidence"
    if truncated:
        return "insufficient_evidence"
    if signals & {"loss", "zero_copy"}:
        return "deletion_signal"
    if mask or signals & {"partial_loss", "uncertain_loss", "filtered", "other"}:
        return "masked"
    if full or (span is None and full_fragments):
        return "depth_present"
    return "insufficient_evidence"


def review_span(db, window, masks, allele):
    chrom, pos, ref, _ = allele
    review = dict(state="specialized_analysis_required", reason="outside_short_allele_scope")
    if not MAX_LENGTH < len(ref) <= _MAX_SPAN or not set(ref) <= set("ACGT"):
        return review
    end = pos + len(ref) - 1
    mask = masks.reason(chrom, pos, end)
    span = window.span_summary(chrom, pos, ref) if window else None
    if span:
        review["span"] = dict(span, event_mask=mask)
    events, truncated = _events(db, allele)
    review.update(structural_observations=events, events_truncated=truncated)
    if is_long_deletion(allele):
        start = pos + 1  # Exclude the surviving VCF anchor.
        for event in events:
            event["deletion_evidence"] = _classify(event, chrom, start, end)
        fragments = _alignment_depth(db, chrom, start, end)
        signals = {e["deletion_evidence"] for e in events}
        review["long_deletion"] = {
            "start": start, "end": end, "event_mask": mask,
            "state": _state(signals, mask, truncated, span, fragments, end - pos),
            "fragment_depth": fragments,
        }
    return review
