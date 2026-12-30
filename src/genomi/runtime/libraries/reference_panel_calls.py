"""Validate public VCF calls before reducing a panel locus to copy counts."""

from __future__ import annotations

from ...active_genome_index.anchor_calls import AnchorCall, reconcile_calls
from ...active_genome_index.filtering import is_passing_call
from ...active_genome_index.observations import called_indices
from ...active_genome_index.phase_sets import phase_links
from ...active_genome_index.sample_fields import format_keys, parse_sample, sample_metrics


def passing_samples(fmt: bytes, calls: bytes, alt_count: int) -> bool:
    if fmt == b"GT":
        return b":" not in calls
    try:
        layout = fmt.decode("ascii")
        keys = format_keys(layout)
        if keys[0] != "GT":
            return False
        for sample in calls.decode("ascii").split("\t"):
            if "FT" in keys and not is_passing_call("PASS", parse_sample(layout, sample)):
                return False
            gt, depth, quality = sample_metrics(layout, sample, allele_count=alt_count + 1)
            if depth == 0 or (quality == 0 and gt and not gt.strip("0/|")):
                return False
    except ValueError:
        return False
    return True


def concordant_split_calls(rows: list[list[bytes]], *, text_ps: bool | None) -> bool:
    """Retain original ALT indexes and copy identities on split panel rows."""
    layouts = []
    columns = []
    for fields in rows:
        ref = fields[3].decode("ascii", errors="replace").upper()
        alts = fields[4].decode("ascii", errors="replace").upper().split(",")
        layouts.append((ref, alts, fields[8].decode("ascii")))
        columns.append(fields[9].decode("ascii").split("\t"))
    for samples in zip(*columns, strict=True):
        calls = []
        for (ref, alts, fmt), raw in zip(layouts, samples, strict=True):
            sample = parse_sample(fmt, raw)
            gt = sample["GT"]
            indices = called_indices(gt, alts)
            if len(indices) != 2:
                return False
            bases = tuple(ref if i == 0 else alts[i - 1] for i in indices)
            calls.append(AnchorCall(bases, ref, tuple(alts), phase_links(gt, sample, text_ps=text_ps)))
        if reconcile_calls(calls) is None:
            return False
    return True
