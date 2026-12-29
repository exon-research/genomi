from __future__ import annotations

import json
from importlib import resources as importlib_resources
from pathlib import Path
from typing import Any

from ...active_genome_index.anchor_calls import AnchorCall, reconcile_calls
from ...active_genome_index.array_genotypes import is_array_genotype_record
from ...active_genome_index.filtering import is_passing_call
from ...active_genome_index.observations import observed_alleles_from_record
from ...active_genome_index.overlap_calls import MAX_LOCUS_RECORDS
from ...active_genome_index.phase_sets import Phase, relative_phase
from ...active_genome_index.reference_coverage import reference_issue
from ...coordinates import chromosome_key
from ...runtime.parameters.observations import DEPTH, GQ
from ..variant import variant_lookup

JsonObject = dict[str, Any]
PGX_MARKER_DEFINITION_RESOURCE = ("data", "star_marker_definitions.json")
_STAR_CATALOG_CACHE: dict[str, Any] | None = None


def marker_definition_catalog() -> dict[str, Any]:
    global _STAR_CATALOG_CACHE
    if _STAR_CATALOG_CACHE is None:
        resource = importlib_resources.files(__package__).joinpath(*PGX_MARKER_DEFINITION_RESOURCE)
        payload = json.loads(resource.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("definition_sets"), list):
            raise RuntimeError("PGx marker definition data must define definition_sets")
        _STAR_CATALOG_CACHE = payload
    return dict(_STAR_CATALOG_CACHE)


def marker_definitions_by_gene() -> dict[str, dict[str, Any]]:
    return {
        str(definition["gene"]).upper(): definition
        for definition in marker_definition_catalog()["definition_sets"]
        if isinstance(definition, dict) and definition.get("gene")
    }


STAR_DEFINITIONS: dict[str, dict[str, Any]] = marker_definitions_by_gene()


def implemented_marker_definition_genes() -> list[str]:
    return sorted(STAR_DEFINITIONS)


def call_star_alleles(
    *,
    gene: str,
    genome_build: str = "GRCh38",
    db: str | Path | None = None,
    shared_db: str | Path | None = None,
    include_active_genome_index: bool = True,
    include_known_active_genome_indexes: bool = False,
    include_fail: bool = False,
    limit: int = 20,
) -> JsonObject:
    gene_symbol = str(gene or "").strip().upper()
    if not gene_symbol:
        return {
            "status": "needs_pharmacogene",
            "gene": None,
            "implemented_marker_definition_genes": implemented_marker_definition_genes(),
            "missing_inputs": ["gene"],
        }
    definition = STAR_DEFINITIONS.get(gene_symbol)
    if definition is None:
        return {
            "status": "unsupported_gene",
            "gene": gene_symbol,
            "implemented_marker_definition_genes": implemented_marker_definition_genes(),
    }
    if not include_active_genome_index and not include_known_active_genome_indexes and db is None:
        marker_calls = [_marker_without_sample_context({**marker, "gene": gene_symbol}) for marker in definition["markers"]]
        return {
            "status": "no_sample_context",
            "gene": gene_symbol,
            "genome_build": genome_build,
            "definition_set": definition["definition_set"],
            "definition_scope": definition.get("definition_scope", marker_definition_catalog().get("curation_scope")),
            "marker_calls": marker_calls,
            "called_star_alleles": [],
            "diplotype": _no_sample_diplotype(gene_symbol),
            "traceability": {
                "definition_sources": definition["sources"],
                "marker_definitions": definition["markers"],
            },
            "warnings": [],
            "missing_inputs": ["active_genome_index", "agi_id", "known_diplotype", "known_phenotype", "known_activity_score"],
        }

    marker_calls = []
    warnings: list[str] = []
    for marker in definition["markers"]:
        marker = {**marker, "gene": gene_symbol}
        lookup = variant_lookup.lookup_variant(
            rsid=marker["rsid"],
            marker_alleles=(marker["reference_allele"], marker["effect_allele"]),
            genome_build=genome_build,
            db=db,
            shared_db=shared_db,
            include_active_genome_index=include_active_genome_index,
            include_known_active_genome_indexes=include_known_active_genome_indexes,
            include_fail=include_fail,
            limit=limit,
        )
        marker_calls.append(_marker_call(marker, lookup))
        warnings.extend(str(item) for item in lookup.get("warnings") or [])

    called = _called_star_alleles(marker_calls)
    diplotype = _infer_cyp2c19(marker_calls, definition, called)
    return {
        "status": "completed",
        "gene": gene_symbol,
        "genome_build": genome_build,
        "definition_set": definition["definition_set"],
        "definition_scope": definition.get("definition_scope", marker_definition_catalog().get("curation_scope")),
        "marker_calls": marker_calls,
        "called_star_alleles": called or [],
        "diplotype": diplotype,
        "traceability": {
            "definition_sources": definition["sources"],
            "marker_definitions": definition["markers"],
        },
        "warnings": sorted(set(warnings)),
    }


def _marker_without_sample_context(marker: JsonObject) -> JsonObject:
    return {
        **marker,
        "evidence_status": "no_active_genome_index_selected",
        "effect_allele_count": None,
        "sample_calls": [],
        "lookup_summary": {
            "sample_match_count": 0,
            "public_context_keys": [],
        },
    }


def _marker_call(marker: JsonObject, lookup: JsonObject) -> JsonObject:
    matches = lookup.get("sample_context", {}).get("matches") or []
    support_context = lookup.get("support_context") if isinstance(lookup.get("support_context"), dict) else {}
    genotype_support = [
        item
        for item in support_context.get("genotype_support") or []
        if isinstance(item, dict)
    ]
    sample_calls = [_sample_marker_call(match, marker) for match in matches]
    evidence_status, count = _resolve_marker(sample_calls, marker, genotype_support, lookup)
    return {
        **marker,
        "evidence_status": evidence_status,
        "effect_allele_count": count,
        "sample_calls": sample_calls,
        "genotype_support": genotype_support,
        "target_inventory": lookup.get("target_inventory") if isinstance(lookup.get("target_inventory"), dict) else {},
        "lookup_summary": {
            "sample_match_count": int(lookup.get("sample_context", {}).get("count") or 0),
            "public_context_keys": sorted((lookup.get("public_context") or {}).keys()),
        },
    }


def _sample_marker_call(match: JsonObject, marker: JsonObject) -> JsonObject:
    alleles = observed_alleles_from_record(match)
    issue = None
    if not alleles:
        issue = "no_call"
    elif len(alleles) != 2:
        issue = "unsupported_ploidy"
    elif set(alleles) - {marker["reference_allele"], marker["effect_allele"]}:
        issue = "unexpected_alleles"
    elif is_array_genotype_record(match):
        if not is_passing_call(match.get("filter"), match.get("sample")):
            issue = "filtered"
    elif match.get("ref") != marker["reference_allele"]:
        issue = "reference_mismatch"
    else:
        issue = reference_issue(match, min_depth=DEPTH.value(), min_genotype_quality=GQ.value())
    return {
        "called": issue is None,
        **({"issue": issue} if issue else {}),
        "observed_alleles": alleles,
        "effect_allele_count": alleles.count(marker["effect_allele"]) if alleles else None,
        "genotype": match.get("genotype"),
        "chrom": match.get("chrom"),
        "pos": match.get("pos"),
        "ref": match.get("ref"),
        "alt": match.get("alt"),
        "filter": match.get("filter"),
        "genotype_filter": (match.get("sample") or {}).get("FT"),
        "depth": match.get("depth"),
        "genotype_quality": match.get("genotype_quality"),
        "sample_index": match.get("sample_index"),
        "agi_source_format": match.get("agi_source_format"),
        "agi_id": match.get("agi_id"),
    }


def _resolve_marker(
    calls: list[JsonObject], marker: JsonObject, support: list[JsonObject], lookup: JsonObject,
) -> tuple[str, int | None]:
    if len(calls) > MAX_LOCUS_RECORDS or any(
        warning.endswith((":sample_context_incomplete", ":support_context_incomplete"))
        for warning in lookup.get("warnings") or []
    ):
        return "incomplete_marker_evidence", None
    origins = {
        (row["agi_id"], row["sample_index"], chromosome_key(row["chrom"] or ""), row["pos"])
        for row in calls
    }
    if not origins:
        return "not_observed_in_active_genome_index", None
    if len(origins) != 1:
        return "conflicting_genotypes", None
    effect, ref = marker["effect_allele"], marker["reference_allele"]
    targets = [row for row in support if row.get("alt") == effect and row.get("ref") == ref]
    if any(row.get("issue") == "no_call" for row in calls) or any(row["support_status"] == "no_call" for row in targets):
        return "no_call", None
    if any(row["site_observation"].get("site_status") == "conflicting_genotypes" for row in targets):
        return "conflicting_genotypes", None
    if not any(row["called"] for row in calls):
        return calls[0]["issue"], None
    if targets:
        if len(targets) != 1:
            return "conflicting_genotypes", None
        target = targets[0]
        site = target["site_observation"]
        source = site.get("source_record") or {}
        origin = (target["agi_id"], source.get("sample_index"), chromosome_key(target["chrom"]), target["pos"])
        bases = tuple(site.get("allele_bases") or ())
        if (origin not in origins or len(bases) != 2 or set(bases) - {ref, effect}
                or set(site.get("unconfirmed_alternate_alleles", ())) - {ref, effect}):
            return "conflicting_genotypes", None
        if site.get("record_type") != "consumer_array" and target["support_status"] not in {"supported", "not_observed"}:
            return "unresolved_genotype", None
        # A split row constrains only the ALT copies it actually lists.
        # The reader has already checked linked phases over the whole locus.
        observations = [
            AnchorCall(tuple(observed_alleles_from_record(row)), row["ref"], tuple(row["alts"]), None)
            for row in lookup["sample_context"]["matches"]
        ]
        if reconcile_calls([AnchorCall(bases, None, (), None), *observations]) is None:
            return "conflicting_genotypes", None
    else:
        # Named-record access may not authorize a whole-locus query.
        genotypes = {tuple(sorted(row["observed_alleles"])) for row in calls}
        if len(genotypes) != 1:
            return "conflicting_genotypes", None
        bases = genotypes.pop()
    count = bases.count(effect)
    return ("observed_effect_allele" if count else "observed_reference_or_other_allele"), count


def _effect_phases(marker: JsonObject) -> list[Phase]:
    phases = []
    for row in marker["genotype_support"]:
        if row.get("alt") == marker["effect_allele"] and row.get("ref") == marker["reference_allele"]:
            site = row["site_observation"]
            for phase in site.get("allele_phases", []):
                phases.append(phase if site["allele_bases"][0] == marker["effect_allele"] else phase[::-1])
    return phases


def _called_star_alleles(marker_calls: list[JsonObject]) -> list[JsonObject] | None:
    sample_contigs = {
        (row["agi_id"], row["sample_index"], chromosome_key(row["chrom"] or ""))
        for marker in marker_calls
        for row in marker["sample_calls"] if row["called"]
    }
    effects = [marker for marker in marker_calls if marker["effect_allele_count"]]
    if len(sample_contigs) != 1 or sum(marker["effect_allele_count"] for marker in effects) > 2:
        return None
    if len(effects) == 2 and relative_phase(_effect_phases(effects[0]), _effect_phases(effects[1])) != "trans":
        return None
    alleles = []
    for call in effects:
        for _ in range(call["effect_allele_count"]):
            alleles.append(
                {
                    "gene": call.get("gene"),
                    "star_allele": call["star_allele"],
                    "function": call["function"],
                    "support": call["evidence_status"],
                    "genotype_support": call.get("genotype_support") or [],
                    "rsid": call["rsid"],
                }
            )
    return alleles


def _no_sample_diplotype(gene: str) -> JsonObject:
    return {
        "gene": gene,
        "possible_diplotype": None,
        "predicted_phenotype": None,
        "marker_support_status": "no_sample_context",
        "limitations": [
            "Marker definitions are available as public context.",
            "Sample diplotype and phenotype require an Active Genome Index or another explicit sample PGx call.",
            "Clinical medication actionability uses drug-specific guideline context and clinician review.",
        ],
    }


def _infer_cyp2c19(marker_calls: list[JsonObject], definition: JsonObject, called: list[JsonObject] | None) -> JsonObject:
    observed_statuses = {"observed_effect_allele", "observed_reference_or_other_allele"}
    observed_all_markers = all(call["evidence_status"] in observed_statuses for call in marker_calls)
    allele_tokens = []
    phenotype = None
    marker_support_status = "marker_evidence_only"
    if observed_all_markers and called is not None:
        allele_tokens = [allele["star_allele"] for allele in called]
        allele_tokens.extend([definition["normal_function_allele"]] * (2 - len(allele_tokens)))
        no_function = sum(allele["function"] == "no_function" for allele in called)
        increased = sum(allele["function"] == "increased_function" for allele in called)
        marker_support_status = "common_marker_subset_observed"
        if no_function >= 2:
            phenotype = "poor_metabolizer"
        elif no_function == 1:
            phenotype = "intermediate_metabolizer"
        elif increased >= 2:
            phenotype = "ultrarapid_metabolizer"
        elif increased == 1:
            phenotype = "rapid_metabolizer"
        else:
            phenotype = "normal_metabolizer"
    return {
        "gene": definition.get("gene"),
        "possible_diplotype": "/".join(allele_tokens) if allele_tokens else None,
        "predicted_phenotype": phenotype,
        "marker_support_status": marker_support_status,
        "limitations": [
            "This call uses a small marker subset intended for evidence triage.",
            "Reference or *1 assignment uses observed reference calls across the definition set or another validated caller.",
            "Clinical medication actionability uses drug-specific guideline context and clinician review.",
        ],
    }
