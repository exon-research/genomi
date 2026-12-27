"""Identify alternative calls before exporting an observation to another operation."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, InvalidOperation

from ....evidence import envelope
from ._common import JsonObject, _as_dicts, _as_list
from .calls import value


def _key(field: str, v: object) -> str | Decimal:
    text = " ".join(str(v).split()).casefold()
    if field == "activity_score":
        try:
            score = Decimal(text)
            if score.is_finite():
                return score
        except InvalidOperation:
            pass
    if field == "diplotype":
        return "/".join(sorted(text.split("/")))
    return text


def classify(rows: list[JsonObject], artifacts: JsonObject) -> set[str]:
    """Keep all candidates. Only unambiguous sample results may become known inputs."""
    uncertain: set[str] = set()
    distinct: dict[tuple[str, str], set[str | Decimal]] = defaultdict(set)
    for row in rows:
        gene = row["gene"]
        for field in ("diplotype", "phenotype", "activity_score"):
            item = value(row.get(field))
            if item is None:
                continue
            text = " ".join(str(item).split()).casefold()
            if " or " in text or (field != "diplotype" and " / " in text):
                uncertain.add(gene)
            distinct[gene, field].add(_key(field, item))

    uncertain.update(gene for (gene, _), labels in distinct.items() if len(labels) > 1)
    # A projection limit cannot turn several source records into a unique call.
    for name in ("calls_only", "named_allele_match_json", "phenotype_json"):
        summary = artifacts.get(name) or {}
        if summary.get("truncated"):
            uncertain.update(row["gene"] for row in rows)
    report = (artifacts.get("report_json") or {}).get("recommendations") or {}
    if report.get("truncated"):
        uncertain.update(row["gene"] for row in rows if row.get("annotation"))
    for gene_record in _as_dicts((artifacts.get("phenotype_json") or {}).get("records")):
        for key in ("source_diplotypes", "recommendation_diplotypes"):
            if any(_alternatives(d) for d in _as_dicts(gene_record.get(key))):
                uncertain.add(str(gene_record.get("gene") or "").strip().upper())
    for record in _as_dicts(report.get("records")):
        for call in _as_dicts(record.get("gene_calls")):
            if _alternatives(call):
                uncertain.add(str(call.get("gene") or "").strip().upper())
    uncertain.discard("")
    for row in rows:
        annotation = row.get("annotation") or {}
        if row["gene"] in uncertain or any(gene in uncertain for gene in annotation.get("genes", [])):
            row["sample_relevance"] = {"state": "ambiguous_sample_call", "matched_sample_evidence_ids": []}
            row["readiness"] = envelope.CANNOT_ANSWER_YET
    return uncertain


def _alternatives(diplotype: JsonObject) -> bool:
    return (
        len({str(v).casefold() for item in _as_list(diplotype.get("phenotypes")) if (v := value(item)) is not None}) > 1
    )
