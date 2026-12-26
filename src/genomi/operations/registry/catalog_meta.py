from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from ...runtime.research_parameters import parameter_groups
from ..catalog import TOOL_CATALOG_FILENAME, load_tool_catalog
from .errors import JsonObject

PROJECT_ROOT = Path(__file__).resolve().parents[4]
TOOL_CATALOG = load_tool_catalog()
TOOL_CATALOG_OPERATIONS: dict[str, JsonObject] = {
    str(name): value
    for name, value in (TOOL_CATALOG.get("operations") or {}).items()
    if isinstance(value, dict)
}


WRITE_OPERATIONS = {
    "active_genome_index.join_sites",
    "active_genome_index.approve_access",
    "active_genome_index.revoke_access",
    "active_genome_index.migrate",
    "active_genome_index.archive_originals",
    "active_genome_index.extract_originals",
    "active_genome_index.collect_archive",
    "active_genome_index.export_backup",
    "active_genome_index.restore_backup",
    "active_genome_index.prepare_transfer",
    "active_genome_index.export_transfer",
    "active_genome_index.restore_transfer",
    "active_genome_index.reanalyze",
    "active_genome_index.move_originals",
    "active_genome_index.remove",
    "active_genome_index.select_user",
    "active_genome_index.rename_user",
    "active_genome_index.assign_user_genome",
    "active_genome_index.set_default_user",
    "genomi.set_response_profile",
    "genomi.install",
    "active_genome_index.clear_default_user",
    "active_genome_index.clear_selection",
    "genomi.parse_source",
    "active_genome_index.classify_callset_qc",
    "active_genome_index.classify_genotype_support",
    "active_genome_index.classify_region_callability",
    "clinvar.match_variants",
    "clinvar.scan_candidates",
    "clinvar.query_matches",
    "variant.match_effect_predictions",
    "health_markers.review_genome",
    "evidence_updates.record_finding_snapshot",
    "evidence_updates.compare_finding_snapshot",
    "gnomad.fetch_population_frequency",
    "research.record",
    "pharmacogenomics.prepare_outside_call_tsv",
    "pharmacogenomics.run_pharmcat",
    "prs.check_score_overlap",
    "prs.import_scoring_file",
    "prs.import_reference_genotypes",
    "journal.append_entry",
}


EVIDENCE_PRODUCING_OPERATIONS: frozenset[str] = frozenset(
    {
        "active_genome_index.classify_callset_qc",
        "active_genome_index.query_records",
        "active_genome_index.join_sites",
        "active_genome_index.classify_genotype_support",
        "active_genome_index.classify_region_callability",
        "clinvar.match_variants",
        "nutrigenomics.retrieve_domain_markers",
        "nutrigenomics.retrieve_variant_records",
        "phenotype.normalize_terms",
        "prs.search_scores",
        "prs.fetch_score_metadata",
        "sequence.analyze",
        "sequence.check_primers",
        "sequence.classify_kozak",
        "sequence.find_orfs",
        "sequence.find_restriction_sites",
        "sequence.match_reference",
        "sequence.translate",
        "sequence.verify_protein_substitution",
        "variant.resolve",
        "variant.find_gene_variants",
        "variant.fetch_rsid_coordinates",
        "variant.fetch_effect_predictions",
        "variant.match_effect_predictions",
        "variant.query_effect_predictions",
        "phenotype.plan_risk_investigation",
        "pharmacogenomics.review_medication",
        "clinvar.scan_candidates",
        "clinvar.query_matches",
        "phenotype.compare_disease_evidence",
        "phenotype.compare_gene_hpo_evidence",
        "phenotype.compare_drug_target_evidence",
        "functional_genomics.compare_gene_perturbation",
        "gwas.compare_variant_associations",
        "gwas.compare_gene_associations",
        "phenotype.retrieve_disease_drug_targets",
        "phenotype.retrieve_gene_disease_associations",
        "phenotype.retrieve_trait_gene_records",
        "functional_genomics.retrieve_perturbation_records",
        "functional_genomics.query_geo",
        "functional_genomics.import_perturbation_table",
        "pathway.retrieve_members",
        "cell_type.retrieve_markers",
        "region.retrieve_features",
        "gnomad.fetch_population_frequency",
        "pharmacogenomics.fetch_pgxdb",
        "pharmacogenomics.fetch_clinpgx",
        "pharmacogenomics.fetch_fda_labels",
        "pharmacogenomics.preflight_pharmcat",
        "pharmacogenomics.run_pharmcat",
        "pharmacogenomics.describe_gene_requirements",
        "pharmacogenomics.import_pharmcat_artifacts",
        "pharmacogenomics.validate_outside_call_tsv",
        "pharmacogenomics.prepare_outside_call_tsv",
        "research.build_target_packet",
        "variant.gather_allele_context",
        "variant.gather_gene_context",
        "research.inspect_publications",
        "research.fetch_source_records",
        "research.query",
        "research.search",
        "research.record",
        "ancestry.check_sample_overlap",
        "ancestry.project_pca",
        "ancestry.estimate_population_context",
        "prs.check_score_overlap",
        "prs.calculate_score",
        "health_markers.review_genome",
        "health_markers.scan_markers",
        "evidence_updates.record_finding_snapshot",
        "evidence_updates.compare_finding_snapshot",
        "health_markers.relate_measurements",
        "rare_variants.triage_candidates",
        "rare_variants.screen_secondary_findings",
    }
)

# Operations whose completed call a journal entry may rest on. The records the
# host itself wrote into research memory are its own words, read back.
JOURNAL_LINKABLE_OPERATIONS: frozenset[str] = EVIDENCE_PRODUCING_OPERATIONS - {
    "research.record",
    "research.query",
    "research.search",
}


TOP_LEVEL_FUNCTION_SCHEMA_KEYWORDS = ("oneOf", "anyOf", "allOf", "enum", "not")


def _without_top_level_schema_combinators(schema: JsonObject) -> JsonObject:
    compatible = dict(schema)
    notes: list[str] = []
    for keyword in TOP_LEVEL_FUNCTION_SCHEMA_KEYWORDS:
        if keyword not in compatible:
            continue
        value = compatible.pop(keyword)
        note = _schema_constraint_note(keyword, value)
        if note:
            notes.append(note)
    if notes:
        description = str(compatible.get("description") or "").strip()
        note_text = " ".join(notes)
        compatible["description"] = f"{description} {note_text}".strip()
    return compatible


def _schema_constraint_note(keyword: str, value: Any) -> str:
    if keyword == "not":
        return "Input constraint: see operation documentation for unsupported parameter combinations."
    if keyword == "enum" and isinstance(value, list):
        return f"Input constraint: schema allowed values were {', '.join(map(str, value))}."
    if keyword not in {"oneOf", "anyOf", "allOf"} or not isinstance(value, list):
        return ""

    alternatives: list[str] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        required = item.get("required")
        if isinstance(required, list) and required:
            alternatives.append(", ".join(str(field) for field in required))
    if not alternatives:
        return "Input constraint: see operation documentation for accepted parameter combinations."
    if keyword == "allOf":
        return f"Input constraint: all of these requirement groups apply: {'; '.join(alternatives)}."
    if keyword == "oneOf":
        return f"Supply exactly one group ({' or '.join(alternatives)})."
    return f"Input constraint: provide at least one of these requirement groups: {'; '.join(alternatives)}."


def _operation_scope(name: str) -> str:
    return "write" if name in WRITE_OPERATIONS else "read"


def _data_access(privacy_scope: str) -> tuple[str, ...]:
    return {
        "local_private": ("local_private_artifact",),
        "public_target_only": ("selected_public_targets",),
        "public_variant_only": ("selected_public_variant_targets",),
        "public_metadata": ("public_catalog_metadata",),
        "metadata_only": ("local_artifact_metadata", "public_catalog_metadata"),
        "target_scoped": ("selected_public_targets", "active_genome_index_when_selected"),
        "local_reference_panel_private_projection": (
            "active_genome_index",
            "installed_public_reference_panel",
        ),
    }.get(privacy_scope, ("operation_parameters",))


LOCAL_SOURCE_DEPENDENCIES = frozenset(
    {
        "local_publication_export",
        "local_gencode_gtf",
        "local_encode_ccre_bed",
        "msigdb_hallmark_gmt",
        "source_marker_table",
    }
)


def _operation_dependency_contract(
    *,
    optional_libraries: tuple[str, ...],
    external_io: tuple[str, ...],
    library_check_operation: str,
) -> JsonObject:
    contract: JsonObject = {}
    local_resources = [item for item in external_io if item in LOCAL_SOURCE_DEPENDENCIES]
    external_network = [item for item in external_io if item not in LOCAL_SOURCE_DEPENDENCIES]
    if optional_libraries:
        contract["installedLibraries"] = list(optional_libraries)
        contract["missingInstalledLibraryStatus"] = "requires_library_install"
        contract["libraryCheckOperation"] = library_check_operation or "genomi.check_libraries"
    if external_network:
        contract["externalNetwork"] = external_network
        contract["externalUnavailableStatus"] = "source_unavailable"
    if local_resources:
        contract["localResources"] = local_resources
        contract["localResourceUnavailableStatuses"] = ["requires_library_install", "source_unavailable"]
    return contract


JOURNAL_ENTRY_TYPES = [
    "observation",
    "hypothesis",
    "decision",
    "contradiction",
    "unresolved_question",
    "protocol_note",
    "plan",
    "summary",
]
CAPABILITY_ORDER = [str(item) for item in TOOL_CATALOG.get("capability_order", [])]
NAMESPACE_ORDER = [str(item) for item in TOOL_CATALOG.get("namespace_order", [])]
CAPABILITY_METADATA: dict[str, JsonObject] = {
    str(capability): {
        "title": str(payload.get("title") or capability),
        "start_when": str(payload.get("start_when") or ""),
        "skill_documents": [str(path) for path in payload.get("skill_documents") or []],
        "default_complete": bool(payload.get("default_complete", False)),
        "optional_libraries": list(payload.get("optional_libraries") or []),
        "library_check_operation": str(payload.get("library_check_operation") or ""),
    }
    for capability, payload in (TOOL_CATALOG.get("capabilities") or {}).items()
    if isinstance(payload, dict)
}
CAPABILITY_ENTRY_OPERATIONS = {
    str(capability): tuple(str(name) for name in payload.get("entry_operations", []))
    for capability, payload in (TOOL_CATALOG.get("capabilities") or {}).items()
    if isinstance(payload, dict)
}
CAPABILITY_ENTRY_OPERATION_NAMES = {
    operation_name
    for operation_names in CAPABILITY_ENTRY_OPERATIONS.values()
    for operation_name in operation_names
}


def _operation_catalog_entry(name: str) -> JsonObject:
    try:
        return TOOL_CATALOG_OPERATIONS[name]
    except KeyError as exc:
        raise RuntimeError(f"{TOOL_CATALOG_FILENAME} is missing operation {name!r}") from exc


def _catalog_input_schema(catalog: JsonObject) -> JsonObject:
    return _expand_schema_property_groups(_resolve_schema_refs(catalog.get("input_schema") or {}))


def _expand_schema_property_groups(schema: JsonObject) -> JsonObject:
    group_names = schema.pop("x_genomi_property_groups", [])
    if not group_names:
        return schema
    if not isinstance(group_names, list):
        raise RuntimeError(f"{TOOL_CATALOG_FILENAME} x_genomi_property_groups must be an array")
    fragments = TOOL_CATALOG.get("schema_fragments") or {}
    property_groups = fragments.get("property_groups") or {}
    if not isinstance(property_groups, dict):
        raise RuntimeError(f"{TOOL_CATALOG_FILENAME} schema_fragments.property_groups must be an object")
    property_groups = {**property_groups, **parameter_groups()}
    grouped_properties: JsonObject = {}
    for name in group_names:
        group_name = str(name)
        group = property_groups.get(group_name)
        if not isinstance(group, dict):
            raise RuntimeError(f"{TOOL_CATALOG_FILENAME} has unresolved property group {group_name!r}")
        properties = group.get("properties")
        if not isinstance(properties, dict):
            raise RuntimeError(f"{TOOL_CATALOG_FILENAME} property group {group_name!r} must define properties")
        grouped_properties.update(_resolve_schema_refs(properties))
    direct_properties = schema.get("properties") or {}
    if not isinstance(direct_properties, dict):
        raise RuntimeError(f"{TOOL_CATALOG_FILENAME} input_schema.properties must be an object")
    schema["properties"] = {**grouped_properties, **direct_properties}
    return schema


def _resolve_schema_refs(value: Any, *, seen: tuple[str, ...] = ()) -> Any:
    if isinstance(value, list):
        return [_resolve_schema_refs(item, seen=seen) for item in value]
    if not isinstance(value, dict):
        return deepcopy(value)
    if "$ref" not in value:
        return {str(key): _resolve_schema_refs(item, seen=seen) for key, item in value.items()}

    ref = str(value["$ref"])
    if ref in seen:
        raise RuntimeError(f"{TOOL_CATALOG_FILENAME} has a circular schema reference: {' -> '.join((*seen, ref))}")
    resolved = _resolve_catalog_ref(ref, seen=(*seen, ref))
    overrides = {key: item for key, item in value.items() if key != "$ref"}
    if not overrides:
        return resolved
    if not isinstance(resolved, dict):
        raise RuntimeError(f"{TOOL_CATALOG_FILENAME} schema reference {ref!r} cannot be merged with overrides")
    merged = dict(resolved)
    merged.update(_resolve_schema_refs(overrides, seen=(*seen, ref)))
    return merged


def _resolve_catalog_ref(ref: str, *, seen: tuple[str, ...]) -> Any:
    if not ref.startswith("#/"):
        raise RuntimeError(f"{TOOL_CATALOG_FILENAME} only supports local schema references, got {ref!r}")
    current: Any = TOOL_CATALOG
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if not isinstance(current, dict) or part not in current:
            raise RuntimeError(f"{TOOL_CATALOG_FILENAME} has unresolved schema reference {ref!r}")
        current = current[part]
    return _resolve_schema_refs(deepcopy(current), seen=seen)


def _catalog_tuple(catalog: JsonObject, key: str) -> tuple[Any, ...]:
    value = catalog.get(key)
    if isinstance(value, list):
        return tuple(value)
    if isinstance(value, tuple):
        return value
    if value in (None, ""):
        return ()
    return (value,)


def _operation_namespace(name: str) -> str:
    return name.split(".", 1)[0] if "." in name else name


# Dispatch authority is independent of discovery.
DIRECT_CAPABILITIES = frozenset({"genomi", "journal"})
