"""Find records in a public literature, trial-registry or drug-label source.

One query goes to one source and comes back as that source's own records:
identifier, title, dates and the source's page. No source needs a key or an
account. Genomi does not read the records or rank them beyond the source's
own order.
"""

from __future__ import annotations

from typing import Any

from ...evidence import envelope as evidence
from ...runtime.http_json import fetch_json_with_trace
from ...runtime.libraries import manager as library_manager

JsonObject = dict[str, Any]

# Each source's name in an operation's `external_io` is its name here followed by `_api`.
LIBRARIES = {
    "pubmed": "pubmed-eutils",
    "clinicaltrials_gov": "clinicaltrials-gov",
    "openfda_drug_label": "openfda-drug-label",
}
OPERATION = "research.fetch_source_records"
_BAD_REQUEST = 400
_PRODUCT_CHARACTERS = 80
_OPENFDA_OPERATORS = {"AND", "OR", "NOT"}
_TRIAL_FIELDS = "NCTId,BriefTitle,OverallStatus,Phase,Condition,InterventionName,StartDate,LastUpdatePostDate"


def fetch_source_records(source: str, query: str, *, limit: int = 10, timeout: int = 30) -> JsonObject:
    base = library_manager.api_base(LIBRARIES[source])
    calls: list[JsonObject] = []
    found = _FETCH[source](base, query, limit, calls, timeout)
    result: JsonObject = {"source": source, "query": query, "source_calls": calls}
    context = dict(operation=OPERATION, query_scope={"source": source, "query": query, "limit": limit})
    if found is None and len(calls) == 1 and calls[0].get("status") == _BAD_REQUEST:
        # The source read the query and refused it as written: a different query is needed, not a retry.
        return {
            **result,
            "status": "out_of_scope_for_input",
            "coverage_state": "out_of_scope_for_input",
            "evidence_envelope": evidence.envelope(
                **context,
                finding_state=evidence.NOT_ASSESSED,
                answer_readiness=evidence.CANNOT_ANSWER_YET,
                coverage=_coverage(consulted=source),
                observations={"reason": "query_refused_by_source"},
            ),
        }
    if found is not None and found[0] > 0 and not found[1]:
        found = None  # The source counted matches and none of its records could be read.
    if found is None:
        return {
            **result,
            "status": "source_unavailable",
            "coverage_state": "source_unavailable",
            "evidence_envelope": evidence.envelope(
                **context,
                finding_state=evidence.NOT_ASSESSED,
                answer_readiness=evidence.CANNOT_ANSWER_YET,
                coverage=_coverage(unavailable=source),
            ),
        }
    total, records = found
    result.update(status="completed", matching_record_count=total, record_count=len(records), records=records)
    if not records:
        return {
            **result,
            "coverage_state": "in_scope_empty",
            "evidence_envelope": evidence.empty_consulted_scope(
                **context, coverage=_coverage(consulted=source), requires_for_true_negative=[evidence.REQ_SCOPE_ALIGNMENT],
            ),
        }
    unread = min(total, limit) - len(records)
    observations = {"returned_records": len(records), "matching_records": total}
    if unread:
        observations["unread_records"] = unread
    return {
        **result,
        "coverage_state": "data_returned",
        "evidence_envelope": evidence.evidence_present(
            **context,
            coverage=_coverage(consulted=source, unavailable=source if unread else None),
            answer_readiness=evidence.SCOPED_ANSWER_ONLY,
            observations=observations,
        ),
    }


def _coverage(*, consulted: str | None = None, unavailable: str | None = None) -> JsonObject:
    return {
        "libraries": [],
        "consulted_sources": [consulted] if consulted else [],
        "unavailable_sources": [unavailable] if unavailable else [],
        "materialization": [],
    }


def _pubmed(base: str, query: str, limit: int, calls: list[JsonObject], timeout: int) -> tuple[int, list[JsonObject]] | None:
    found = fetch_json_with_trace(
        base, "esearch.fcgi", raw_calls=calls, timeout=timeout,
        query={"db": "pubmed", "retmode": "json", "sort": "relevance", "retmax": str(limit), "term": query},
    )
    search = found.get("esearchresult") if _usable(found) else None
    if not _usable(search) or not isinstance(search.get("idlist"), list):
        return None
    total = _count(search.get("count"), search["idlist"], limit)
    if total is None:
        return None
    pmids = list(dict.fromkeys(
        pmid for pmid in search["idlist"]
        if isinstance(pmid, str) and pmid.isascii() and pmid.isdigit() and not pmid.startswith("0")
    ))
    if not pmids:
        return total, []
    summaries = fetch_json_with_trace(
        base, "esummary.fcgi", raw_calls=calls, timeout=timeout,
        query={"db": "pubmed", "retmode": "json", "id": ",".join(pmids)},
    )
    by_pmid = summaries.get("result") if _usable(summaries) else None
    if not _usable(by_pmid):
        return None
    records = []
    for pmid in pmids:
        entry = by_pmid.get(pmid)
        if not _usable(entry) or str(entry.get("uid", pmid)) != pmid:
            continue
        if not any(_text(entry.get(key)) for key in ("title", "fulljournalname", "source", "pubdate")):
            continue
        authors = [author.get("name") for author in _dicts(entry.get("authors")) if _text(author.get("name"))]
        records.append(_kept({
            "record_id": f"PMID:{pmid}",
            "title": _text(entry.get("title")),
            "journal": _text(entry.get("fulljournalname")) or _text(entry.get("source")),
            "published": _text(entry.get("pubdate")),
            "authors": authors[:5],
            "author_count": len(authors),
            "publication_types": _texts(entry.get("pubtype")),
            "doi": next((_text(item.get("value")) for item in _dicts(entry.get("articleids")) if item.get("idtype") == "doi"), None),
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
        }))
    return total, records


def _trials(base: str, query: str, limit: int, calls: list[JsonObject], timeout: int) -> tuple[int, list[JsonObject]] | None:
    found = fetch_json_with_trace(
        base, "studies", raw_calls=calls, timeout=timeout,
        query={"query.term": query, "pageSize": str(limit), "countTotal": "true", "fields": _TRIAL_FIELDS},
    )
    if not _usable(found) or not isinstance(found.get("studies"), list):
        return None
    total = _count(found.get("totalCount"), found["studies"], limit)
    if total is None:
        return None
    records = []
    for study in _dicts(found["studies"]):
        if not _usable(study):
            continue
        protocol = study.get("protocolSection") if isinstance(study.get("protocolSection"), dict) else {}
        section = {name: value for name, value in protocol.items() if isinstance(value, dict)}
        trial_id = _text(section.get("identificationModule", {}).get("nctId"))
        if not trial_id:
            continue
        status = section.get("statusModule", {})
        records.append(_kept({
            "record_id": trial_id,
            "title": _text(section.get("identificationModule", {}).get("briefTitle")),
            "status": _text(status.get("overallStatus")),
            "phases": _texts(section.get("designModule", {}).get("phases")),
            "conditions": _texts(section.get("conditionsModule", {}).get("conditions")),
            "interventions": [
                name for name in (_text(item.get("name")) for item in _dicts(section.get("armsInterventionsModule", {}).get("interventions")))
                if name
            ],
            "start_date": _text((status.get("startDateStruct") or {}).get("date")) if isinstance(status.get("startDateStruct"), dict) else None,
            "last_update_posted": _text((status.get("lastUpdatePostDateStruct") or {}).get("date"))
            if isinstance(status.get("lastUpdatePostDateStruct"), dict) else None,
            "url": f"https://clinicaltrials.gov/study/{trial_id}",
        }))
    return total, records


def _labels(base: str, query: str, limit: int, calls: list[JsonObject], timeout: int) -> tuple[int, list[JsonObject]] | None:
    found = fetch_json_with_trace(
        base, "drug/label.json", raw_calls=calls, timeout=timeout,
        query={"search": _all_terms(query), "limit": str(limit)},
        not_found_payload={"meta": {"results": {"total": 0}}, "results": []},  # openFDA answers no match with 404.
    )
    if not _usable(found) or not isinstance(found.get("results"), list):
        return None
    meta = found.get("meta") if isinstance(found.get("meta"), dict) else {}
    counts = meta.get("results") if isinstance(meta.get("results"), dict) else {}
    total = _count(counts.get("total"), found["results"], limit)
    if total is None:
        return None
    records = []
    for label in _dicts(found["results"]):
        if not _usable(label):
            continue
        names = label.get("openfda") if isinstance(label.get("openfda"), dict) else {}
        set_id = _text(label.get("set_id"))
        if not set_id:
            continue
        records.append(_kept({
            "record_id": set_id,
            "generic_names": _texts(names.get("generic_name")),
            "brand_names": _texts(names.get("brand_name")),
            # A label filed without product names still lists its product in its own words.
            "product": None if names.get("generic_name") or names.get("brand_name")
            else next((text[:_PRODUCT_CHARACTERS] for text in _texts(label.get("spl_product_data_elements"))), None),
            "manufacturers": _texts(names.get("manufacturer_name")),
            "effective": _text(label.get("effective_time")),
            # The label's own section names, so the host knows what the label covers before opening it.
            "sections": sorted(name for name, value in label.items() if isinstance(value, list) and not name.endswith("_table")),
            "url": f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={set_id}",
        }))
    return total, records


def _all_terms(query: str) -> str:
    """openFDA reads a space between terms as OR. A query with no operator of its own asks for every term."""
    terms, term, quoted = [], "", False
    for character in query:
        if character == '"':
            quoted = not quoted
        if character.isspace() and not quoted:
            if term:
                terms.append(term)
            term = ""
        else:
            term += character
    if term:
        terms.append(term)
    if quoted or any(term in _OPENFDA_OPERATORS for term in terms) or any(bracket in query for bracket in "()[]"):
        return query
    return " AND ".join(terms)


_FETCH = {"pubmed": _pubmed, "clinicaltrials_gov": _trials, "openfda_drug_label": _labels}


def _usable(payload: object) -> bool:
    return isinstance(payload, dict) and not any(
        value for key, value in payload.items() if key.lower() in {"error", "errors", "errorlist"}
    )


def _count(value: object, page: list[Any], limit: int) -> int | None:
    try:
        total = int(str(value))
    except ValueError:
        return None
    return total if len(page) <= min(total, limit) else None


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _texts(value: object) -> list[str]:
    return [item.strip() for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []


def _dicts(value: object) -> list[JsonObject]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _kept(record: JsonObject) -> JsonObject:
    return {name: value for name, value in record.items() if value not in (None, [], "")}
