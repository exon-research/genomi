from __future__ import annotations

from ...capabilities.functional_genomics import evidence_acquisition, geo, screen
from ...capabilities.journal import journal
from ...capabilities.research import intent_research
from .coerce import (
    _bool,
    _int,
    _list_dict,
    _list_str,
    _path,
    _str,
    _with_context,
)
from .errors import JsonObject, OperationError


def _screen_retrieve_experiment_records(params: JsonObject) -> JsonObject:
    return screen.retrieve_public_screen_records(
        context=_str(params, "context"),
        genes=_list_str(params, "genes"),
        organism=params.get("organism"),
        cell_line=params.get("cell_line"),
        perturbation=params.get("perturbation"),
        assay=params.get("assay"),
        phenotype=params.get("phenotype"),
        sources=_list_str(params, "perturbation_sources"),
        biogrid_orcs_access_key=params.get("biogrid_orcs_access_key"),
        depmap_gene_effect_url=params.get("depmap_gene_effect_url"),
        depmap_model_url=params.get("depmap_model_url"),
        limit=_int(params, "limit", 100),
        semantic_context=params.get("semantic_context"),
    )


def _screen_query_geo(params: JsonObject) -> JsonObject:
    return geo.query_geo_datasets(
        context=_str(params, "context"),
        genes=_list_str(params, "genes"),
        organism=params.get("organism"),
        cell_line=params.get("cell_line"),
        perturbation=params.get("perturbation"),
        assay=params.get("assay"),
        phenotype=params.get("phenotype"),
        accession=params.get("accession"),
        limit=_int(params, "limit", 25),
        semantic_context=params.get("semantic_context"),
        ncbi_api_key=params.get("ncbi_api_key"),
        ncbi_email=params.get("ncbi_email"),
        ncbi_tool=params.get("ncbi_tool"),
    )


def _screen_import_table_evidence_records(params: JsonObject) -> JsonObject:
    column_map = params.get("column_map") if isinstance(params.get("column_map"), dict) else None
    return evidence_acquisition.extract_screen_table_evidence_records(
        _path(params, "table"),
        context=_str(params, "context"),
        genes=_list_str(params, "genes"),
        column_map=column_map,
        delimiter=params.get("delimiter"),
        source_title=params.get("source_title"),
        source_url=params.get("source_url"),
        source_type=params.get("source_type"),
        organism=params.get("organism"),
        cell_line=params.get("cell_line"),
        perturbation=params.get("perturbation"),
        assay=params.get("assay"),
        phenotype=params.get("phenotype"),
        limit=_int(params, "limit", 500),
    )


def _screen_answer_gene(params: JsonObject) -> JsonObject:
    resolved = _with_context(params, db=True, allow_shared_db_without_vcf=True)
    return intent_research.answer_screen_gene_context(
        _path(resolved, "db"),
        context=_str(resolved, "context"),
        genes=_list_str(resolved, "genes"),
        source_records=_list_dict(resolved, "source_records"),
        organism=resolved.get("organism"),
        cell_line=resolved.get("cell_line"),
        perturbation=resolved.get("perturbation"),
        assay=resolved.get("assay"),
        phenotype=resolved.get("phenotype"),
        search_stored_research=_bool(resolved, "search_stored_research", True),
        retrieve_native=_bool(resolved, "retrieve_native", True),
        perturbation_sources=_list_str(resolved, "perturbation_sources"),
        biogrid_orcs_access_key=resolved.get("biogrid_orcs_access_key"),
        depmap_gene_effect_url=resolved.get("depmap_gene_effect_url"),
        depmap_model_url=resolved.get("depmap_model_url"),
        limit=_int(resolved, "limit", 25),
        semantic_context=resolved.get("semantic_context"),
    )


def _journal_error(exc: journal.JournalError) -> OperationError:
    return OperationError(exc.code, exc.message)


def _journal_append_entry(params: JsonObject) -> JsonObject:
    links = _list_dict(params, "evidence_links") or _list_dict(params, "links")
    single_link = params.get("link")
    if not links and isinstance(single_link, dict):
        links = [dict(single_link)]
    try:
        return journal.append_entry(
            scope=params.get("scope"),
            entry_id=params.get("entry_id"),
            entry_type=params.get("entry_type"),
            content=params.get("content"),
            title=params.get("title"),
            tags=params.get("tags"),
            target=params.get("target"),
            evidence_links=links,
            decision_status=params.get("decision_status"),
            created_by=params.get("created_by"),
            amendment_type=params.get("amendment_type"),
            rationale=params.get("rationale"),
            cited_entry_ids=params.get("cited_entry_ids"),
            supersedes_entry_id=params.get("supersedes_entry_id"),
            deduplication_key=params.get("deduplication_key"),
        )
    except journal.JournalError as exc:
        raise _journal_error(exc) from exc


def _journal_search_entries(params: JsonObject) -> JsonObject:
    try:
        return journal.search_entries(
            scope=params.get("scope"),
            text=params.get("text") or params.get("query"),
            target=params.get("target"),
            tag=params.get("tag"),
            tags=params.get("tags"),
            entry_type=params.get("entry_type"),
            created_by=params.get("created_by"),
            evidence_operation=params.get("evidence_operation"),
            limit=_int(params, "limit", 25),
            semantic_context=params.get("semantic_context"),
        )
    except journal.JournalError as exc:
        raise _journal_error(exc) from exc


def _journal_summarize_notebook(params: JsonObject) -> JsonObject:
    try:
        return journal.summarize_notebook(
            scope=params.get("scope"),
            target=params.get("target"),
            tags=params.get("tags"),
            limit=_int(params, "limit", 8),
        )
    except journal.JournalError as exc:
        raise _journal_error(exc) from exc


def _journal_export_memory_artifact(params: JsonObject) -> JsonObject:
    try:
        return journal.export_memory_artifact(
            scope=params.get("scope"),
            include_private_evidence=_bool(params, "include_private_evidence"),
        )
    except journal.JournalError as exc:
        raise _journal_error(exc) from exc
