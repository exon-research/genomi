"""What differs between two readings of a genome's carried ClinVar classifications."""

from __future__ import annotations

from collections import Counter
from typing import Any

from ...evidence.store.constants import CANDIDATE_EVIDENCE_GROUPS
from ..clinvar.carried_classifications import canonical_significance, evidence_groups, observed_genotypes
from .conditions import IDENTIFIERS, changed_conditions, identifier_coverage

JsonObject = dict[str, Any]

RECLASSIFIED = "reclassified"
REVIEW_STATUS_CHANGED = "review_status_changed"
NEWLY_MATCHED = "newly_matched"
NO_LONGER_MATCHED = "no_longer_matched"
CONTEXT_CHANGED = "context_changed"
CHANGE_KINDS = (RECLASSIFIED, REVIEW_STATUS_CHANGED, CONTEXT_CHANGED, NEWLY_MATCHED, NO_LONGER_MATCHED)
_CLASSIFICATION_FIELDS = ("clinical_significance", "review_status")
_CONTEXT_FIELDS = ("conditions", "genes", "genotype")
COMPARED_FIELDS = _CLASSIFICATION_FIELDS + _CONTEXT_FIELDS
PATHOGENIC_GROUP = "clinvar_p_lp"
UNGROUPED = "other_classification"

_GROUP_ORDER = {group: index for index, (group, _description) in enumerate(CANDIDATE_EVIDENCE_GROUPS)}
_IDENTITY_FIELDS = ("clinvar_id", "chrom", "pos", "ref", "alt", "rsid", "sample_record_id", "allele_id", "match_basis",
                    "sample_call_state", "locus_issues", "genotype_alts", "observed_genotypes", *_CONTEXT_FIELDS)


def compare_classifications(
    earlier: dict[str, JsonObject], current: dict[str, JsonObject], *, limit: int, offset: int = 0
) -> JsonObject:
    """Classify every ClinVar record of either reading as changed or unchanged.

    Counts cover every record; each change list holds at most ``limit`` rows,
    ordered so pathogenic, conflicting, and uncertain classifications come first.
    """

    changes: dict[str, list[JsonObject]] = {kind: [] for kind in CHANGE_KINDS}
    unchanged = 0
    for key, now in current.items():
        before = earlier.get(key)
        if before is None:
            changes[NEWLY_MATCHED].append(_change(now, to=now))
        elif canonical_significance(before.get("clinical_significance")) != canonical_significance(
            now.get("clinical_significance")
        ):
            change = _change(now, before=before, to=now)
            if _review(before) != _review(now):
                change["review_status_also_changed"] = True
            changes[RECLASSIFIED].append(change)
        elif _review(before) != _review(now):
            changes[REVIEW_STATUS_CHANGED].append(_change(now, before=before, to=now))
        elif _changed_context(before, now):
            changes[CONTEXT_CHANGED].append(_change(now, before=before, to=now))
        else:
            unchanged += 1
    for key, before in earlier.items():
        if key not in current:
            changes[NO_LONGER_MATCHED].append(_change(before, before=before))

    coverage = identifier_coverage(earlier, current)
    comparison: JsonObject = {
        "compared_fields": [*COMPARED_FIELDS, *([IDENTIFIERS] if coverage["with_identifiers_compared"] else [])],
        "condition_identifier_coverage": coverage,
        "change_counts": {**{kind: len(rows) for kind, rows in changes.items()}, "unchanged": unchanged},
        "change_counts_by_evidence_group": {
            kind: _group_transition_counts(rows) for kind, rows in changes.items() if rows
        },
        "pathogenic_classification_change_count": sum(
            1 for row in changes[RECLASSIFIED]
            if (_side_group(row, "from") == PATHOGENIC_GROUP) != (_side_group(row, "to") == PATHOGENIC_GROUP)
        ),
        "truncated_change_lists": [kind for kind, rows in changes.items() if len(rows) > offset + limit],
    }
    if offset and not any(len(rows) > offset for rows in changes.values()):
        raise ValueError("Change cursor exceeds available results.")
    for kind, rows in changes.items():
        comparison[kind] = sorted(rows, key=_row_order)[offset : offset + limit]
    return comparison


def classification_group_counts(classifications: dict[str, JsonObject]) -> dict[str, int]:
    """How many carried ClinVar records sit in each evidence group."""

    counts = Counter(_primary_group(item.get("clinical_significance")) for item in classifications.values())
    return {group: counts[group] for group in sorted(counts, key=_group_rank)}


def _review(record: JsonObject) -> str:
    return str(record.get("review_status") or "").replace("conflicting_interpretations", "conflicting_classifications")


def _changed_context(before: JsonObject, after: JsonObject) -> list[str]:
    changed = changed_conditions(before, after)
    if before.get("genes") != after.get("genes"):
        changed.append("genes")
    if observed_genotypes(before) != observed_genotypes(after):
        changed.append("genotype")
    return changed


def _change(identity: JsonObject, *, before: JsonObject | None = None, to: JsonObject | None = None) -> JsonObject:
    change = {field: identity[field] for field in _IDENTITY_FIELDS if field in identity}
    if (before is None or to is None) and identity.get(IDENTIFIERS):
        change[IDENTIFIERS] = identity[IDENTIFIERS]
    if before is not None:
        change["from"] = _stated_classification(before)
    if to is not None:
        change["to"] = _stated_classification(to)
    if before is not None and to is not None:
        for field in _changed_context(before, to):
            change.pop(field, None)
            change["from"][field] = before.get(field)
            change["to"][field] = to.get(field)
            if field == "genotype":
                for detail in ("genotype_alts", "observed_genotypes"):
                    change.pop(detail, None)
                    for side, source in (("from", before), ("to", to)):
                        if detail in source:
                            change[side][detail] = source[detail]
    if str(identity.get("clinvar_id", "")).isdigit():
        change["variation_url"] = f"https://www.ncbi.nlm.nih.gov/clinvar/variation/{identity['clinvar_id']}/"
    return change


def _stated_classification(classification: JsonObject) -> JsonObject:
    return {field: classification.get(field) for field in _CLASSIFICATION_FIELDS}


def _group_transition_counts(rows: list[JsonObject]) -> list[JsonObject]:
    counts: Counter[tuple[str | None, str | None]] = Counter(
        (_side_group(row, "from"), _side_group(row, "to")) for row in rows
    )
    ordered = sorted(counts, key=lambda pair: (min(_group_rank(group) for group in pair if group), pair[0] or "", pair[1] or ""))
    return [
        {
            **({"from": before} if before else {}),
            **({"to": after} if after else {}),
            "count": counts[(before, after)],
        }
        for before, after in ordered
    ]


def _side_group(row: JsonObject, side: str) -> str | None:
    return _primary_group(row[side]["clinical_significance"]) if side in row else None


def _primary_group(clinical_significance: str | None) -> str:
    groups = evidence_groups(clinical_significance)
    return groups[0] if groups else UNGROUPED


def _row_groups(row: JsonObject) -> set[str]:
    return {
        group
        for side in ("from", "to")
        if side in row
        for group in evidence_groups(row[side]["clinical_significance"])
    }


def _group_rank(group: str) -> int:
    return _GROUP_ORDER.get(group, len(_GROUP_ORDER))


def _row_order(row: JsonObject) -> tuple[int, int, str, int, str]:
    rank = min((_group_rank(group) for group in _row_groups(row)), default=len(_GROUP_ORDER))
    chrom = str(row.get("chrom") or "")
    autosome = int(chrom) if chrom.isdigit() else 99
    return (rank, autosome, chrom, int(row.get("pos") or 0), str(row.get("clinvar_id") or ""))
