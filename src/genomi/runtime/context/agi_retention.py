"""Explain the recovery boundary of one approved AGI, without probing the original files."""
from __future__ import annotations

from ...active_genome_index.source_intake.arrays import SUPPORTED_CONSUMER_ARRAY_FORMATS


def _input_scope(member, fmt, role, panels, tracks):
    """A FASTQ pair is one evidence source, keyed by the first mate's member."""
    row = {"member": member, "format": fmt}
    if fmt in SUPPORTED_CONSUMER_ARRAY_FORMATS:
        row["scope"] = "assayed_array_sites"
    elif role in {"structural", "copy_number"}:
        row["scope"] = role + "_events"
    elif fmt in {"vcf", "gvcf", "genome"}:
        row["scope"] = "recorded_calls_and_intervals"
    elif fmt in {"fastq", "bam", "cram"}:
        row["scope"] = "derived_observations"
        track = tracks.get(member)
        row["genome_track"] = track["state"] if track else "not_retained"
        if fmt == "fastq":
            panel = panels.get(member)
            if not panel:
                row["targeted_reads"] = "not_retained"
            else:
                row["targeted_reads"] = "bounded_examples" if panel["retained_pair_links"] else "no_examples"
                row["cftr_repeat"] = panel["repeat"]["state"]
                row["screen_targets"] = panel["allele_count"]
    else:
        row["scope"] = "unknown"
    return row


def assessment(agi_reader, fmt, evidence, *, mode, verified_originals):
    """Distinguish data never supplied, data lost in compact mode and a verified archive."""
    panels = {p["member"]: p for p in evidence.get("read_panels", ())}
    tracks = {t["member"]: t for t in evidence.get("genome_tracks", ())}
    for track in evidence.get("genome_tracks", ()):
        for member in track.get("shared_members", ()):
            tracks[member] = track
    if fmt == "multi":
        members = [(m["member"], m["format"], m["role"])
                   for m in agi_reader.agi_member_sources() if m["role"] != "reads_2"]
    else:
        members = [(0, fmt, None)]
    inputs = [_input_scope(*member, panels, tracks) for member in members]
    formats = {row["format"] for row in inputs}
    alignments = formats & {"bam", "cram"}
    reads = bool(alignments or "fastq" in formats)
    offline = ["query", "verify_integrity"]
    needs = ["byte_exact_recovery", "reparse"]
    data = {"input_scope": inputs, "offline_operations": offline}
    if not reads:
        data["not_supplied"] = ["sequencing_reads"]
    else:
        needs.append("realign_all_available_reads")
        data["requires_reference"] = ["realign_all_available_reads"]
        if "cram" in formats:
            data["requires_reference"].append("decode_cram_alignments")
        if alignments:
            needs.append("revisit_all_alignment_records")
        if "fastq" in formats:
            needs.append("inspect_sequences_outside_retained_examples")
    if any(t["state"] == "observed" and t.get("covered_positions") for t in tracks.values()):
        offline.append("query_retained_position_counts")
    if any(p["allele_count"] for p in panels.values()):
        offline.append("review_retained_targets")
    if any(p["retained_pair_links"] for p in panels.values()) or any(
        t.get("exceptional_examples") for t in tracks.values()
    ) or (alignments and verified_originals):
        offline.append("inspect_reads")
    if mode == "compact":
        data["requires_external_originals"] = needs
    else:
        data["requires_archive"] = needs
        if verified_originals:
            offline.append("extract_originals")
    if agi_reader.readiness.get("agi_sample_count", 1) == 1:
        offline.extend(["append", "export_backup", "export_transfer"])
        # No backup path or independent digest has been supplied to this operation.
        data["backup"] = {
            "export_scope": "analysis_and_archive" if mode == "complete" else "analysis_only",
            "verification": "not_checked",
            "verify_with": "active_genome_index.verify_backup",
        }
    return data
