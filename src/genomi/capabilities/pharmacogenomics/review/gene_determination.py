"""Say what the Active Genome Index determined for the hard pharmacogenes.

CYP2D6 and the HLA risk alleles decide the most serious drug reactions, and
neither is determined by the record classes an Active Genome Index holds. This
module reads the curated determination catalog, observes the markers the data
type does carry, and returns one record per gene or HLA allele stating what was
determined, what was not, and what evidence would determine it.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ....active_genome_index.observations import observed_alleles_from_record
from .. import pgx_determination
from ._common import JsonObject, _dedupe, _normalize_gene, _normalize_rsid

DETERMINATION_UNDETERMINED = "structural_and_copy_number_alleles_not_determined"
DETERMINATION_SPECIALIZED_CALL = "specialized_call_supplied"
DETERMINATION_NO_SAMPLE_CONTEXT = "no_sample_context"
DETERMINATION_TAG_VARIANT_OBSERVED = "proxy_tag_variant_allele_observed"
DETERMINATION_TAG_REFERENCE_OBSERVED = "proxy_tag_reference_allele_observed"
DETERMINATION_TAG_NOT_ASSAYED = "proxy_tag_not_assayed"
DETERMINATION_TAG_UNRESOLVED = "proxy_tag_allele_representation_unresolved"
DETERMINATION_NO_TAG = "no_implemented_proxy_tag"

ROW_STRUCTURAL_NOT_DETERMINED = "pharmacogene_structural_alleles_not_determined"
ROW_TAG_VARIANT_OBSERVED = "hla_proxy_tag_variant_allele_observed"
ROW_TAG_REFERENCE_OBSERVED = "hla_proxy_tag_reference_allele_observed"
ROW_NOT_DETERMINED = "hla_allele_not_determined_from_this_data_type"

_ROW_STATE_PRIORITY = (
    ROW_NOT_DETERMINED,
    ROW_STRUCTURAL_NOT_DETERMINED,
    ROW_TAG_VARIANT_OBSERVED,
    ROW_TAG_REFERENCE_OBSERVED,
)


def build_pharmacogene_determination(
    *,
    drug: str | None,
    genes: list[str],
    genome_build: str,
    db: str | Path | None,
    shared_db: str | Path | None,
    include_active_genome_index: bool,
    include_known_active_genome_indexes: bool,
    limit: int,
    sample_lookups: list[JsonObject],
    known_sample_pgx_evidence: list[JsonObject],
    sample_context_requested: bool,
    active_genome_index_context_available: bool,
    ancestry_context_provider: Callable[[], JsonObject] | None = None,
) -> JsonObject | None:
    """One determination record per hard pharmacogene or HLA allele in scope."""

    selected = [gene for gene in _dedupe([_normalize_gene(gene) for gene in genes]) if gene in pgx_determination.determination_genes()]
    if not selected:
        return None
    lookups = _LookupCache(
        sample_lookups=sample_lookups,
        genome_build=genome_build,
        db=db,
        shared_db=shared_db,
        include_active_genome_index=include_active_genome_index,
        include_known_active_genome_indexes=include_known_active_genome_indexes,
        limit=limit,
        enabled=sample_context_requested and active_genome_index_context_available,
    )
    ancestry = _AncestryContext(ancestry_context_provider)
    structural_genes = pgx_determination.structural_variation_sensitive_genes()
    records: list[JsonObject] = []
    for gene in selected:
        definition = structural_genes.get(gene)
        if definition is not None:
            records.append(
                _structural_gene_record(
                    gene=gene,
                    definition=definition,
                    lookups=lookups,
                    known_sample_pgx_evidence=known_sample_pgx_evidence,
                    sample_context_requested=sample_context_requested,
                )
            )
        for hla_record in pgx_determination.hla_records_for_gene(gene, drug=drug):
            records.append(
                _hla_allele_record(
                    catalog_record=hla_record,
                    lookups=lookups,
                    ancestry=ancestry,
                    sample_context_requested=sample_context_requested,
                )
            )
    return _summary(records, sample_context_requested=sample_context_requested)


def row_gene_determination(gene: str | None, determination: JsonObject | None) -> JsonObject | None:
    """The compact determination state a medication-review row carries."""

    gene_symbol = _normalize_gene(gene)
    if not gene_symbol or not isinstance(determination, dict):
        return None
    records = [record for record in determination.get("records") or [] if record.get("gene") == gene_symbol]
    states = [state for state in (_row_state(record) for record in records) if state]
    if not states:
        return None
    state = min(states, key=_ROW_STATE_PRIORITY.index)
    payload: JsonObject = {"state": state}
    coverage_states = _dedupe([str(record.get("coverage_state")) for record in records if record.get("coverage_state")])
    if coverage_states:
        payload["coverage_state"] = (
            pgx_determination.OUT_OF_SCOPE_FOR_INPUT
            if pgx_determination.OUT_OF_SCOPE_FOR_INPUT in coverage_states
            else coverage_states[0]
        )
    allele_classes = _dedupe(
        [
            str(item.get("allele_class"))
            for record in records
            for item in record.get("not_determinable_allele_classes") or []
        ]
    )
    if allele_classes:
        payload["not_determinable_allele_classes"] = allele_classes
    hla_alleles = _dedupe([str(record.get("hla_allele")) for record in records if record.get("hla_allele")])
    if hla_alleles:
        payload["hla_alleles"] = hla_alleles
    proxy_tags = _dedupe(
        [str((record.get("proxy_tag") or {}).get("rsid")) for record in records if record.get("proxy_tag")]
    )
    if proxy_tags:
        payload["proxy_tag_rsids"] = proxy_tags
    confirmation = _dedupe(
        [str(item) for record in records for item in record.get("confirmation_required") or []]
    )
    if confirmation:
        payload["confirmation_required"] = confirmation
    return payload


def _row_state(record: JsonObject) -> str | None:
    state = str(record.get("determination_state") or "")
    if state == DETERMINATION_UNDETERMINED:
        return ROW_STRUCTURAL_NOT_DETERMINED
    if state in {DETERMINATION_TAG_NOT_ASSAYED, DETERMINATION_TAG_UNRESOLVED, DETERMINATION_NO_TAG}:
        return ROW_NOT_DETERMINED
    if state in {DETERMINATION_TAG_VARIANT_OBSERVED, DETERMINATION_TAG_REFERENCE_OBSERVED}:
        if record.get("coverage_state") == pgx_determination.OUT_OF_SCOPE_FOR_INPUT:
            return ROW_NOT_DETERMINED
        return (
            ROW_TAG_VARIANT_OBSERVED
            if state == DETERMINATION_TAG_VARIANT_OBSERVED
            else ROW_TAG_REFERENCE_OBSERVED
        )
    return None


def _structural_gene_record(
    *,
    gene: str,
    definition: JsonObject,
    lookups: _LookupCache,
    known_sample_pgx_evidence: list[JsonObject],
    sample_context_requested: bool,
) -> JsonObject:
    specialized_call = _specialized_call_for_gene(
        gene=gene,
        known_sample_pgx_evidence=known_sample_pgx_evidence,
        accepted_sources=[str(item) for item in definition.get("specialized_call_sources") or []],
    )
    record: JsonObject = {
        "gene": gene,
        "determination_class": definition["determination_class"],
        "marker_scope": definition["marker_scope"],
        "not_determinable_allele_classes": definition["not_determinable_allele_classes"],
        "diplotype_assignment_rule": definition["diplotype_assignment_rule"],
        "required_evidence": definition["required_evidence"],
        "next_operations": definition["next_operations"],
        "sources": definition["sources"],
    }
    if not sample_context_requested:
        record["determination_state"] = DETERMINATION_NO_SAMPLE_CONTEXT
        return record
    record["marker_observations"] = [
        _marker_observation(marker, lookups) for marker in definition["determination_markers"]
    ]
    record["active_genome_index_data_types"] = lookups.data_types()
    if specialized_call:
        record["determination_state"] = DETERMINATION_SPECIALIZED_CALL
        record["coverage_state"] = pgx_determination.DATA_RETURNED
        record["specialized_call"] = specialized_call
        return record
    record["determination_state"] = DETERMINATION_UNDETERMINED
    record["coverage_state"] = pgx_determination.OUT_OF_SCOPE_FOR_INPUT
    return record


def _hla_allele_record(
    *,
    catalog_record: JsonObject,
    lookups: _LookupCache,
    ancestry: _AncestryContext,
    sample_context_requested: bool,
) -> JsonObject:
    record: JsonObject = {
        "gene": _normalize_gene(catalog_record["gene"]),
        "hla_allele": catalog_record["hla_allele"],
        "determination_class": catalog_record["determination_class"],
        "drug_contexts": catalog_record["drug_contexts"],
        "confirmation_required": catalog_record["confirmation_required"],
        "next_operations": catalog_record["next_operations"],
        "sources": catalog_record["sources"],
    }
    proxy_tag = catalog_record.get("proxy_tag")
    if not isinstance(proxy_tag, dict):
        record["determination_state"] = DETERMINATION_NO_TAG
        record["no_proxy_tag_reason"] = catalog_record.get("no_proxy_tag_reason")
        if sample_context_requested:
            record["coverage_state"] = pgx_determination.OUT_OF_SCOPE_FOR_INPUT
        return record
    record["proxy_tag"] = proxy_tag
    record["proxy_tag_boundary"] = "proxy_requires_clinical_hla_typing_to_confirm"
    if not sample_context_requested:
        record["determination_state"] = DETERMINATION_NO_SAMPLE_CONTEXT
        return record

    observation = _tag_observation(proxy_tag, lookups)
    record["observation"] = observation
    observation_state = str(observation["observation_state"])
    if observation_state == pgx_determination.MARKER_NOT_OBSERVED:
        record["determination_state"] = DETERMINATION_TAG_NOT_ASSAYED
        record["coverage_state"] = pgx_determination.OUT_OF_SCOPE_FOR_INPUT
        record["active_genome_index_data_types"] = lookups.data_types()
        return record
    if observation_state == pgx_determination.ALLELES_OUTSIDE_DEFINITION:
        record["determination_state"] = DETERMINATION_TAG_UNRESOLVED
        record["coverage_state"] = pgx_determination.OUT_OF_SCOPE_FOR_INPUT
        record["active_genome_index_data_types"] = lookups.data_types()
        return record
    record["determination_state"] = (
        DETERMINATION_TAG_VARIANT_OBSERVED
        if observation_state == pgx_determination.VARIANT_ALLELE_OBSERVED
        else DETERMINATION_TAG_REFERENCE_OBSERVED
    )
    validity = pgx_determination.population_validity(
        validated_reference_populations=[str(code) for code in proxy_tag.get("validated_reference_populations") or []],
        ancestry_context=ancestry.context(),
    )
    record["population_validity"] = validity
    record["coverage_state"] = (
        pgx_determination.OUT_OF_SCOPE_FOR_INPUT
        if validity["state"] == pgx_determination.POPULATION_VALIDITY_OUTSIDE
        else pgx_determination.DATA_RETURNED
    )
    record["active_genome_index_data_types"] = lookups.data_types()
    return record


def _marker_observation(marker: JsonObject, lookups: _LookupCache) -> JsonObject:
    observation = _observe(marker, lookups)
    return {
        "rsid": marker["rsid"],
        "reference_allele": marker["reference_allele"],
        "variant_allele": marker["variant_allele"],
        "star_alleles_with_variant_allele": marker["star_alleles_with_variant_allele"],
        **observation,
    }


def _tag_observation(proxy_tag: JsonObject, lookups: _LookupCache) -> JsonObject:
    return {"rsid": proxy_tag["rsid"], **_observe(proxy_tag, lookups)}


def _observe(marker: JsonObject, lookups: _LookupCache) -> JsonObject:
    called_match: JsonObject = {}
    observed_alleles: list[str] = []
    for match in lookups.matches_for(str(marker["rsid"])):
        alleles = observed_alleles_from_record(match)
        if alleles:
            called_match = match
            observed_alleles = alleles
            break
    observation: JsonObject = dict(
        pgx_determination.marker_observation_state(
            reference_allele=str(marker["reference_allele"]),
            variant_allele=str(marker["variant_allele"]),
            observed_alleles=observed_alleles,
        )
    )
    if called_match.get("genotype"):
        observation["genotype"] = str(called_match["genotype"])
    if called_match.get("agi_source_format"):
        observation["agi_source_format"] = str(called_match["agi_source_format"])
    return observation


def _specialized_call_for_gene(
    *,
    gene: str,
    known_sample_pgx_evidence: list[JsonObject],
    accepted_sources: list[str],
) -> JsonObject | None:
    for evidence in known_sample_pgx_evidence:
        if _normalize_gene(evidence.get("gene")) != gene:
            continue
        source = evidence.get("source") if isinstance(evidence.get("source"), dict) else {}
        source_id = str(source.get("source_id") or "")
        if accepted_sources and source_id not in accepted_sources:
            continue
        if not any(evidence.get(key) for key in ("known_diplotype", "known_phenotype", "known_activity_score")):
            continue
        return {
            "source_id": source_id,
            "evidence_class": evidence.get("evidence_class"),
            "verification_status": evidence.get("status"),
            "known_diplotype": evidence.get("known_diplotype"),
            "known_phenotype": evidence.get("known_phenotype"),
            "known_activity_score": evidence.get("known_activity_score"),
        }
    return None


def _summary(records: list[JsonObject], *, sample_context_requested: bool) -> JsonObject:
    determination_state_counts: dict[str, int] = {}
    coverage_state_counts: dict[str, int] = {}
    for record in records:
        state = str(record.get("determination_state") or "")
        determination_state_counts[state] = determination_state_counts.get(state, 0) + 1
        coverage_state = record.get("coverage_state")
        if coverage_state:
            key = str(coverage_state)
            coverage_state_counts[key] = coverage_state_counts.get(key, 0) + 1
    undetermined_genes = _dedupe(
        [
            str(record["gene"])
            for record in records
            if record.get("determination_state") == DETERMINATION_UNDETERMINED
        ]
    )
    proxy_tag_alleles = _dedupe(
        [
            str(record["hla_allele"])
            for record in records
            if record.get("determination_state")
            in {DETERMINATION_TAG_VARIANT_OBSERVED, DETERMINATION_TAG_REFERENCE_OBSERVED}
        ]
    )
    not_determined_alleles = _dedupe(
        [
            str(record["hla_allele"])
            for record in records
            if record.get("hla_allele")
            and (
                record.get("determination_state")
                in {DETERMINATION_TAG_NOT_ASSAYED, DETERMINATION_TAG_UNRESOLVED, DETERMINATION_NO_TAG}
                or record.get("coverage_state") == pgx_determination.OUT_OF_SCOPE_FOR_INPUT
            )
        ]
    )
    required_evidence = _dedupe(
        [
            *(str(item) for record in records for item in record.get("required_evidence") or []),
            *(
                f"clinical HLA typing for {record['hla_allele']}"
                for record in records
                if record.get("hla_allele") and record.get("determination_state") != DETERMINATION_NO_SAMPLE_CONTEXT
            ),
        ]
    )
    return {
        "policy_id": pgx_determination.policy_id(),
        "sample_context_requested": sample_context_requested,
        "record_count": len(records),
        "determination_state_counts": determination_state_counts,
        "coverage_state_counts": coverage_state_counts,
        "undetermined_genes": undetermined_genes,
        "proxy_tag_alleles": proxy_tag_alleles,
        "not_determined_hla_alleles": not_determined_alleles,
        "required_evidence": required_evidence,
        "records": records,
    }


class _AncestryContext:
    """The ancestry capability's reference-panel context, read at most once."""

    def __init__(self, provider: Callable[[], JsonObject] | None) -> None:
        self._provider = provider
        self._context: JsonObject | None = None

    def context(self) -> JsonObject:
        if self._context is None:
            self._context = (
                dict(self._provider() or {})
                if self._provider is not None
                else {"status": "ancestry_context_not_requested"}
            )
        return self._context


class _LookupCache:
    """Active Genome Index matches per marker rsID, reusing the review's lookups."""

    def __init__(
        self,
        *,
        sample_lookups: list[JsonObject],
        genome_build: str,
        db: str | Path | None,
        shared_db: str | Path | None,
        include_active_genome_index: bool,
        include_known_active_genome_indexes: bool,
        limit: int,
        enabled: bool,
    ) -> None:
        self._genome_build = genome_build
        self._db = db
        self._shared_db = shared_db
        self._include_active_genome_index = include_active_genome_index
        self._include_known_active_genome_indexes = include_known_active_genome_indexes
        self._limit = limit
        self._enabled = enabled
        self._matches: dict[str, list[JsonObject]] = {}
        self._data_types: list[str] = []
        for lookup in sample_lookups:
            self._absorb(lookup)

    def matches_for(self, rsid: str) -> list[JsonObject]:
        normalized = _normalize_rsid(rsid) or rsid
        if normalized in self._matches:
            return self._matches[normalized]
        if not self._enabled:
            self._matches[normalized] = []
            return []
        from ...variant import variant_lookup

        lookup = variant_lookup.lookup_variant(
            rsid=normalized,
            genome_build=self._genome_build,
            db=self._db,
            shared_db=self._shared_db,
            include_active_genome_index=self._include_active_genome_index,
            include_known_active_genome_indexes=self._include_known_active_genome_indexes,
            limit=self._limit,
        )
        self._absorb(lookup)
        return self._matches.setdefault(normalized, [])

    def data_types(self) -> list[str]:
        return list(self._data_types)

    def _absorb(self, lookup: JsonObject) -> None:
        sample_context = lookup.get("sample_context") if isinstance(lookup.get("sample_context"), dict) else {}
        query_rsid = _normalize_rsid((lookup.get("query") or {}).get("rsid"))
        by_rsid: dict[str, list[JsonObject]] = {}
        for match in sample_context.get("matches") or []:
            rsid = _normalize_rsid(match.get("rsid")) or query_rsid
            if not rsid:
                continue
            by_rsid.setdefault(rsid, []).append(match)
        for rsid, matches in by_rsid.items():
            self._matches.setdefault(rsid, []).extend(matches)
        if query_rsid:
            self._matches.setdefault(query_rsid, [])
        for searched in sample_context.get("searched_active_genome_indexes") or []:
            data_type = str(searched.get("agi_source_format") or "").strip().lower()
            if data_type and data_type not in self._data_types:
                self._data_types.append(data_type)
