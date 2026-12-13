"""Bounded inspection of one supplied export. No network, personal context or persistent writes."""

from __future__ import annotations

import hashlib
from collections import Counter
from pathlib import Path
from xml.etree.ElementTree import ParseError

from ...evidence import envelope as evidence
from .publication_records import Record, parse_export

_OPERATION = "research.inspect_publications"
_MAX_BYTES = 16 * 1024 * 1024


def _blocked(reason: str, coverage: Record, *, unavailable: bool = False) -> Record:
    status = "source_unavailable" if unavailable else "out_of_scope_for_input"
    return {
        "status": status,
        "coverage_state": status,
        "evidence_envelope": evidence.envelope(
            operation=_OPERATION,
            finding_state=evidence.NOT_ASSESSED,
            answer_readiness=evidence.CANNOT_ANSWER_YET,
            coverage=coverage,
            observations={"reason": reason},
        ),
    }


def inspect_publications(
    path: Path,
    *,
    pmids: list[str] | None = None,
    include_abstracts: bool = False,
    offset: int = 0,
    limit: int = 5,
) -> Record:
    coverage: Record = {"source": "supplied_export"}
    try:
        if not path.is_file():
            return _blocked("unreadable_export", coverage, unavailable=True)
        with path.open("rb") as stream:
            data = stream.read(_MAX_BYTES + 1)
    except (ValueError, OSError):
        return _blocked("unreadable_export", coverage, unavailable=True)
    if len(data) > _MAX_BYTES:
        return _blocked("export_too_large", {**coverage, "max_bytes": _MAX_BYTES})
    coverage["sha256"] = hashlib.sha256(data).hexdigest()
    try:
        source, records = parse_export(data)
    except (
        ParseError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
    ):
        return _blocked("invalid_publication_export", coverage)

    counts = Counter(r["pmid"] for r in records if "pmid" in r)
    wanted = set(pmids or ())
    matches = [
        (n, row)
        for n, row in enumerate(records, 1)
        if not wanted or row.get("pmid") in wanted
    ]
    coverage.update(source, export_records=len(records), matched_records=len(matches))
    missing = [pmid for pmid in pmids or [] if not counts[pmid]]
    if missing:
        coverage["unmatched_pmids"] = missing
    repeated = [
        key
        for key, count in counts.items()
        if count > 1 and (not wanted or key in wanted)
    ]
    if repeated:
        coverage["repeated_pmids"] = repeated
    if offset and offset >= len(matches):
        return _blocked("offset_outside_matches", coverage)

    selected = []
    for n, row in matches[offset : offset + limit]:
        sections = row.get("abstract_sections", [])
        if not include_abstracts:
            row.pop("abstract_sections", None)
        selected.append(
            {"record_number": n, **row, "abstract_section_count": len(sections)}
        )

    scope = {"offset": offset, "limit": limit, "include_abstracts": include_abstracts}
    if pmids:
        scope["pmids"] = pmids
    context = dict(operation=_OPERATION, query_scope=scope, coverage=coverage)
    if not selected:
        return {
            "status": "completed",
            "coverage_state": "in_scope_empty",
            "evidence_envelope": evidence.empty_consulted_scope(
                **context,
                requires_for_true_negative=[evidence.REQ_SCOPE_ALIGNMENT],
            ),
        }
    result = {
        "status": "completed",
        "coverage_state": "data_returned",
        "evidence_envelope": evidence.evidence_present(
            **context,
            answer_readiness=evidence.SCOPED_ANSWER_ONLY,
            observations={"returned_records": len(selected)},
        ),
        "publications": selected,
    }
    if offset + len(selected) < len(matches):
        result["next_offset"] = offset + len(selected)
    return result
