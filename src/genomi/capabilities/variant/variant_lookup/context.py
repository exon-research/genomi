from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ....runtime.parameters.observations import DEPTH, GQ
from ....active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    ActiveGenomeIndexReader,
)
from ....active_genome_index.observations import observed_alleles_from_record
from ....active_genome_index.record_kinds import RECORD_KIND_ARRAY_NO_CALL, RECORD_KIND_NO_CALL
from ....evidence import envelope as _env
from ....evidence.store.clinvar_release import installed_release, stored_release
from ....evidence.store.research_scope import latest_findings
from ....runtime.context.agi_access import open_approved_agi_revision, session_read_targets
from ....runtime.libraries import manager as library_manager
from ...health_markers.actions import public_marker_actions
from ..effect_evidence import effect_evidence_actions
from .parsing import _chrom_aliases, _dedupe_records
from .queries import (
    _query_active_genome_index,
    _query_clinvar_allele,
    _query_clinvar_locus,
    _query_clinvar_region,
    _query_clinvar_rsid,
    _query_population_allele,
    _query_research_topic,
    _query_research_variant,
    query_identifiers,
)
from .runs import _public_db_descriptor, _run_summary

JsonObject = dict[str, Any]

_NUCLEOTIDES_RE = re.compile(r"[ACGT]+")


def _clinvar_store(stores: list[JsonObject], build: str) -> tuple[JsonObject | None, JsonObject | None]:
    """Use one release for all targets, leaving other stores available for research and frequencies."""
    installed = installed_release(build)
    digest = library_manager.installed_clinvar_digest(build)
    fallback = None
    stale = set()
    unavailable = False
    for store in stores:
        release = stored_release(Path(store["path"]), build)
        if release is None:
            continue
        if release.stale(installed, digest):
            unavailable = True
            if release.version:
                stale.add(release.version)
            continue
        if store["label"] == "explicit_db" and not release.digest:
            return store, None
        if fallback is None:
            fallback = store
    if digest and library_manager.verified_clinvar_index(build, digest):
        path = library_manager.clinvar_index_path(build, digest)
        return {"path": str(path), "label": "clinvar_index", "shared": True}, None
    if not fallback and unavailable:
        return None, {"installed": installed, "stored": sorted(stale)}
    return fallback, None


def _public_context(
    targets: list[JsonObject],
    *,
    evidence_dbs: list[JsonObject],
    genome_build: str,
    limit: int,
    warnings: list[str],
) -> JsonObject:
    clinvar_by_rsid: list[JsonObject] = []
    clinvar_by_allele: list[JsonObject] = []
    clinvar_by_locus: list[JsonObject] = []
    population_frequencies: list[JsonObject] = []
    reviewed_research: list[JsonObject] = []

    selected, gap = _clinvar_store(evidence_dbs, genome_build)
    if selected and selected["label"] == "clinvar_index":
        evidence_dbs = [*evidence_dbs, selected]
    for database in evidence_dbs:
        path = Path(database["path"])
        label = database["label"]
        use_clinvar = database is selected
        for target in targets:
            target_type = target["target_type"]
            if target_type == "rsid":
                if use_clinvar:
                    clinvar_by_rsid.extend(_query_clinvar_rsid(path, label, str(target["rsid"]), genome_build=genome_build, limit=limit, warnings=warnings))
                if label != "clinvar_index":
                    reviewed_research.extend(_query_research_topic(path, label, str(target["rsid"]), limit=limit, warnings=warnings))
            elif target_type == "allele":
                for chrom_value in _chrom_aliases(str(target["chrom"])):
                    allele = {**target, "chrom": chrom_value}
                    if use_clinvar:
                        clinvar_by_allele.extend(_query_clinvar_allele(path, label, allele, limit=limit, warnings=warnings))
                    if label != "clinvar_index":
                        population_frequencies.extend(_query_population_allele(path, label, allele, limit=limit, warnings=warnings))
                        reviewed_research.extend(_query_research_variant(path, label, allele, limit=limit, warnings=warnings))
            elif use_clinvar and target_type == "locus":
                for chrom_value in _chrom_aliases(str(target["chrom"])):
                    clinvar_by_locus.extend(
                        _query_clinvar_locus(path, label, chrom_value, int(target["pos"]), genome_build=genome_build, limit=limit, warnings=warnings)
                    )
            elif use_clinvar and target_type == "region":
                for chrom_value in _chrom_aliases(str(target["chrom"])):
                    clinvar_by_locus.extend(
                        _query_clinvar_region(
                            path,
                            label,
                            chrom_value,
                            int(target["start"]),
                            int(target["end"]),
                            genome_build=genome_build,
                            limit=limit,
                            warnings=warnings,
                        )
                    )

    return {
        **({"clinvar_release_gap": gap} if gap else {}),
        "evidence_stores": [_public_db_descriptor(database) for database in evidence_dbs],
        "clinvar_by_rsid": _dedupe_records(clinvar_by_rsid, ("evidence_store", "rsid", "chrom", "pos", "ref", "alt", "clinvar_id")),
        "clinvar_by_allele": _dedupe_records(clinvar_by_allele, ("evidence_store", "chrom", "pos", "ref", "alt", "clinvar_id")),
        "clinvar_by_locus": _dedupe_records(clinvar_by_locus, ("evidence_store", "chrom", "pos", "ref", "alt", "clinvar_id")),
        "population_frequencies": _dedupe_records(
            population_frequencies,
            ("evidence_store", "chrom", "pos", "ref", "alt", "source", "population"),
        ),
        "reviewed_research": latest_findings(reviewed_research, scope_key="research_scope"),
    }


def _sample_context(
    targets: list[JsonObject],
    *,
    runs: list[tuple[JsonObject, str]],
    allow_locus_reads: bool,
    include_fail: bool,
    limit: int,
    warnings: list[str],
) -> tuple[JsonObject, dict[str, ActiveGenomeIndexReader]]:
    searched_active_genome_indexes: list[JsonObject] = []
    matches: list[JsonObject] = []
    readers: dict[str, ActiveGenomeIndexReader] = {}
    for run, selection in runs:
        summary = _run_summary(run, selection)
        searched_active_genome_indexes.append(summary)
        agi_path = run.get("agi_path")
        if not agi_path:
            summary["query_available"] = False
            continue
        # The reader is the one door to AGI data. need=VARIANT admits
        # variants_ready indexes while still surfacing schema lifecycle errors
        # as operation-level failures instead of silently turning them into an
        # empty sample context.
        reader = open_approved_agi_revision(
            run,
            need=ActiveGenomeIndexNeed.VARIANT,
            genome_build=run.get("genome_build"),
        )
        reader.for_personal_evidence()
        readers[str(reader.agi_path.resolve(strict=False))] = reader
        summary["active_genome_index_readiness"] = reader.readiness
        if not reader.agi_path.exists():
            summary["query_available"] = False
            summary["availability_note"] = "active_genome_index_not_found"
            continue
        reader.ensure_ready()
        summary["query_available"] = True
        if len(targets) > 1 and all(t["target_type"] == "rsid" for t in targets):
            matches.extend(query_identifiers(
                reader, targets, run=run, selection=selection, include_fail=include_fail,
                limit=limit, warnings=warnings,
            ))
            continue
        for target in targets:
            matches.extend(
                _query_active_genome_index(
                    reader,
                    run=run,
                    selection=selection,
                    target=target,
                    allow_locus_reads=allow_locus_reads,
                    include_fail=include_fail,
                    limit=limit,
                    warnings=warnings,
                )
            )
    # A single source observation can match several targets. Distinct rows
    # with the same GT may disagree on phase, depth or other sample fields.
    deduped_matches = _dedupe_records(matches, ("agi_id", "offset", "sample_index"))
    return (
        {
            "searched_active_genome_indexes": searched_active_genome_indexes,
            "searched_known_active_genome_indexes": any(selection == "known_active_genome_index" for _run, selection in runs),
            "count": len(deduped_matches),
            "matches": deduped_matches,
        },
        readers,
    )


def _support_context(
    targets: list[JsonObject],
    *,
    runs: list[tuple[JsonObject, str]],
    genome_build: str,
    limit: int,
    warnings: list[str],
    opened_agi_readers: dict[str, ActiveGenomeIndexReader] | None = None,
) -> JsonObject:
    genotype_support: list[JsonObject] = []
    if not runs:
        return {"genotype_support": []}
    for run, selection in runs:
        agi_path = run.get("agi_path")
        if not agi_path:
            continue
        reader_key = str(Path(str(agi_path)).resolve(strict=False))
        reader = (opened_agi_readers or {}).get(reader_key)
        if reader is None:
            reader = open_approved_agi_revision(
                run,
                need=ActiveGenomeIndexNeed.REFERENCE,
                genome_build=run.get("genome_build") or genome_build,
            )
        reader.for_personal_evidence()
        if not any(target["target_type"] == "allele" for target in targets):
            continue
        with reader.locus_genotypes() as resolver:
            for target in targets:
                if target["target_type"] != "allele":
                    continue
                try:
                    support = resolver.resolve_locus_genotype(
                        str(target["chrom"]), int(target["pos"]), str(target["ref"]), str(target["alt"]),
                        min_depth=DEPTH.value(), min_genotype_quality=GQ.value(),
                    )
                except Exception:
                    warnings.append("active_genome_index_genotype_support_failed:support_context_incomplete")
                    continue
                row = _support_row_from_reader(
                    support, run=run, selection=selection, target=target,
                    genome_build=reader.genome_build or genome_build,
                )
                if panels := reader.allele_read_evidence(row["chrom"], row["pos"], row["ref"], row["alt"]):
                    row["read_panels"] = panels
                if assessment := reader.retained_allele_assessment(row["chrom"], row["pos"], row["ref"], row["alt"]):
                    row["retained_assessment"] = assessment
                genotype_support.append(row)
    return {
        "genotype_support": _dedupe_records(
            genotype_support[:limit],
            ("agi_id", "chrom", "pos", "ref", "alt", "genome_build", "support_status"),
        ),
    }


def _support_row_from_reader(
    support: JsonObject,
    *,
    run: JsonObject,
    selection: str,
    target: JsonObject,
    genome_build: str,
) -> JsonObject:
    observation = support.get("sample_observation") if isinstance(support.get("sample_observation"), dict) else {}
    return {
        "source": "active_genome_index_reader",
        "agi_id": run.get("agi_id"),
        "sample_slug": run.get("sample_slug"),
        "selection": selection,
        "chrom": str(target["chrom"]),
        "pos": int(target["pos"]),
        "ref": str(target["ref"]),
        "alt": str(target["alt"]),
        "genome_build": genome_build,
        "support_status": support.get("support_status"),
        "evidence_class": support.get("evidence_class"),
        "accepted_report_evidence_classes": support.get("accepted_report_evidence_classes") or [],
        "genotype": observation.get("genotype"),
        "zygosity": observation.get("zygosity"),
        "depth": observation.get("depth"),
        "genotype_quality": observation.get("genotype_quality"),
        "filter": observation.get("filter"),
        "sample_observation": observation,
        "site_observation": support.get("site_observation"),
    }


def _target_inventory(
    *,
    targets: list[JsonObject],
    sample_context: JsonObject,
    public_context: JsonObject,
    support_context: JsonObject,
) -> JsonObject:
    allele_targets = [target for target in targets if target["target_type"] == "allele"]
    support_rows = support_context.get("genotype_support") or []
    frequency_rows = public_context.get("population_frequencies") or []
    research_rows = public_context.get("reviewed_research") or []
    genotype_support_loci = []
    for target in allele_targets[:5]:
        params = {
            "chrom": target["chrom"],
            "pos": target["pos"],
            "ref": target["ref"],
            "alt": target["alt"],
            "genome_build": target.get("genome_build") or "GRCh38",
        }
        genotype_support_loci.append(params)
    return {
        "target_count": len(targets),
        "rsid_targets": [target["rsid"] for target in targets if target["target_type"] == "rsid"],
        "allele_targets": allele_targets,
        "genotype_support_loci": genotype_support_loci,
        "has_sample_matches": bool(sample_context.get("matches")),
        "has_genotype_support": any(_has_observation(row) for row in support_rows),
        "has_population_frequency": bool(frequency_rows),
        "has_reviewed_research": bool(research_rows),
    }


def _unanswered_components(
    *,
    targets: list[JsonObject],
    sample_context: JsonObject,
    public_context: JsonObject,
    support_context: JsonObject,
) -> list[JsonObject]:
    components: list[JsonObject] = []
    if not targets:
        components.append(_unanswered_component("target_resolution", "missing", ["rsid", "chrom", "pos", "ref", "alt", "region", "query"]))
        return components
    if not _has_any_context_evidence(sample_context=sample_context, public_context=public_context, support_context=support_context):
        components.append(_unanswered_component("public_context", "absent", ["condition", "phenotype", "drug", "source_document"]))
    if not sample_context.get("searched_active_genome_indexes"):
        components.append(_unanswered_component("sample_context", "unselected", ["active_genome_index", "agi_id"]))
    elif not sample_context.get("matches"):
        components.append(_unanswered_component("sample_context", "no_match_in_selected_active_genome_indexes", []))
        if all(target.get("target_type") == "rsid" for target in targets):
            # No coordinates were resolved for the rsID, so the genome was searched
            # by rsID label alone; a callset that does not label its records with
            # rsIDs can still carry the variant at its position.
            components.append(_unanswered_component("rsid_coordinates", "unresolved", ["chrom", "pos"]))
    if sample_context.get("matches") and not support_context.get("genotype_support"):
        components.append(_unanswered_component("technical_support", "sample_signal_without_genotype_support", ["genotype_support"]))
    return components


def _unanswered_component(
    component: str,
    state: str,
    missing_inputs: list[str],
) -> JsonObject:
    return {
        "component": component,
        "state": state,
        "missing_inputs": missing_inputs,
    }


def _has_observation(row: JsonObject) -> bool:
    """A failed lookup is a support assessment, not an observed genotype."""
    if row.get("support_status") == "no_call":
        return False
    if row.get("support_status") == "unknown":
        return (row.get("sample_observation") or {}).get("alt_allele_count") is not None
    return bool(row.get("support_status"))


def _has_any_context_evidence(*, sample_context: JsonObject, public_context: JsonObject, support_context: JsonObject) -> bool:
    return bool(
        sample_context.get("matches")
        or any(_has_observation(row) for row in support_context.get("genotype_support") or [])
        or public_context.get("clinvar_by_rsid")
        or public_context.get("clinvar_by_allele")
        or public_context.get("clinvar_by_locus")
        or public_context.get("population_frequencies")
        or public_context.get("reviewed_research")
    )


def _alleles_to_explain(target: JsonObject, sample_context: JsonObject) -> list[JsonObject]:
    """The alleles whose effect a read of this target leaves open.

    An exact-allele target names its allele. A position names none, so the
    alleles the selected genome carries there are used. An rsID or region is
    explained as a whole.
    """

    if target["target_type"] == "allele":
        return [{"ref": target["ref"], "alt": target["alt"]}]
    if target["target_type"] != "locus":
        return [{}]
    carried: list[JsonObject] = []
    aliases = _chrom_aliases(target["chrom"])
    for match in (sample_context or {}).get("matches") or []:
        if match.get("chrom") not in aliases or match.get("pos") != target["pos"]:
            continue
        ref = str(match.get("ref") or "")
        if not _NUCLEOTIDES_RE.fullmatch(ref):
            continue
        for alt in observed_alleles_from_record(match):
            allele = {"ref": ref, "alt": alt}
            if alt != ref and _NUCLEOTIDES_RE.fullmatch(alt) and allele not in carried:
                carried.append(allele)
    return carried or [{}]


def _clinvar_record_found(
    target: JsonObject, allele: JsonObject, public_context: JsonObject, *, clinvar_library_installed: bool
) -> bool | None:
    """Whether ClinVar holds a record of the variant; None when its library was not there to consult."""

    if target["target_type"] == "rsid":
        found = any(record.get("rsid") == target["rsid"] for record in public_context.get("clinvar_by_rsid") or [])
    else:
        found = bool(allele) and any(
            record.get("chrom") in _chrom_aliases(target["chrom"])
            and (record.get("pos"), record.get("ref"), record.get("alt")) == (target["pos"], allele["ref"], allele["alt"])
            for key in ("clinvar_by_allele", "clinvar_by_locus")
            for record in public_context.get(key) or []
        )
    return True if found else (False if clinvar_library_installed else None)


def _build_variant_envelope(
    *,
    targets: list[JsonObject],
    sample_context: JsonObject,
    public_context: JsonObject,
    support_context: JsonObject,
    unanswered_components: list[JsonObject],
    query_scope: JsonObject,
    clinvar_library_installed: bool,
) -> JsonObject:
    has_sample = _has_any_context_evidence(
        sample_context=sample_context,
        public_context={},
        support_context={},
    )
    has_public = _has_any_context_evidence(
        sample_context={},
        public_context=public_context,
        support_context={},
    )
    has_support = _has_any_context_evidence(
        sample_context={},
        public_context={},
        support_context=support_context,
    )
    observations = {
        "target_count": len(targets),
        "sample_match_count": len((sample_context or {}).get("matches") or []) if isinstance(sample_context, dict) else 0,
        "public_record_count": _public_record_count(public_context or {}) if isinstance(public_context, dict) else 0,
        "support_record_count": len((support_context or {}).get("genotype_support") or []) if isinstance(support_context, dict) else 0,
        "unanswered_count": len(unanswered_components),
    }
    # Named and multi-profile reads can both exclude the active selection.
    # Even a search with no matching rows has consulted the approved index.
    indexes = sample_context["searched_active_genome_indexes"]
    searched = any(entry.get("query_available") for entry in indexes)
    # A domain scan can read additional sites. A target-limited approval
    # or a comparison across profiles only supports the public catalog.
    marker_agi_id = None
    if (
        searched and len(indexes) == 1
        and not query_scope["include_known_active_genome_indexes"]
        and not session_read_targets()
    ):
        marker_agi_id = indexes[0].get("agi_id")
    personal_context = _env._personal_context(uses_personal_dna=searched)
    consulted = ["active_genome_index"] if searched else []
    for store in public_context["evidence_stores"]:
        label = store["label"]
        if label == "shared_db":
            label = "shared_evidence_db"
        elif label.startswith("agi:"):
            label = "agi_evidence_db"
        if label not in consulted:
            consulted.append(label)
    coverage = _env._coverage(consulted_sources=consulted)
    next_actions = [
        {
            "action": "fetch_rsid_coordinates",
            "operation": "variant.fetch_rsid_coordinates",
            "params": {"rsid": target["rsid"], "genome_build": query_scope["genome_build"]},
        }
        for target in targets
        if target.get("target_type") == "rsid"
        and any(component["component"] == "rsid_coordinates" for component in unanswered_components)
    ]
    for target in targets:
        for allele in _alleles_to_explain(target, sample_context):
            for action in effect_evidence_actions(
                agi_id=marker_agi_id,
                rsid=target.get("rsid"),
                genome_build=query_scope["genome_build"],
                chrom=target.get("chrom"),
                pos=target.get("pos"),
                ref=allele.get("ref"),
                alt=allele.get("alt"),
                clinvar_record_found=_clinvar_record_found(
                    target, allele, public_context, clinvar_library_installed=clinvar_library_installed
                ),
            ):
                if action not in next_actions:
                    next_actions.append(action)
    support_rows = support_context.get("genotype_support") or []
    sample_rows = sample_context.get("matches") or []
    unresolved = [
        row for row in support_rows
        if not _has_observation(row)
        and (row.get("site_observation") or {}).get("site_status") != "reference_mismatch"
    ]
    unusable_sample = bool(sample_rows) and all(
        row.get("record_kind") in {RECORD_KIND_NO_CALL, RECORD_KIND_ARRAY_NO_CALL} for row in sample_rows
    )
    only_unresolved = (
        len(unresolved) == len(support_rows)
        and (unusable_sample or (bool(unresolved) and all(t["target_type"] == "allele" for t in targets)))
    )
    guidance = []
    if unresolved or unusable_sample:
        guidance.append("genotype_support_insufficient:withhold_personal_allele_claim")
        if only_unresolved and not has_public:
            return _env.not_assessed(
                operation="variant.resolve", reason="genotype_support_insufficient",
                query_scope=query_scope, personal_context=personal_context,
                coverage=coverage, observations=observations, guidance=guidance,
                next_actions=public_marker_actions(next_actions),
            )
    mismatches = sum((row.get("site_observation") or {}).get("site_status") == "reference_mismatch"
                     for row in support_rows)
    if mismatches:
        guidance.append("reference_mismatch:verify_assembly_and_reference_before_interpreting")
        observations["reference_mismatch_count"] = mismatches
        if mismatches == len(support_rows) and not has_public:
            return _env.not_assessed(
                operation="variant.resolve", reason="reference_mismatch",
                query_scope=query_scope, personal_context=personal_context,
                coverage=coverage, observations=observations,
                guidance=guidance,
                next_actions=public_marker_actions(next_actions),
            )
    if not targets:
        return _env.not_assessed(
            operation="variant.resolve",
            reason="No rsID, exact allele, locus, or region target was resolved from the input.",
            query_scope=query_scope,
            personal_context=personal_context,
            coverage=coverage,
            observations=observations,
        )
    if not (has_sample or has_public or has_support) and any(
        action["action"] == "fetch_rsid_coordinates" for action in next_actions
    ):
        # Nothing located the rsID: the installed sources hold no coordinates for
        # it and the genome was searched by label only. The position was never
        # read, so this is not "not observed".
        return _env.not_assessed(
            operation="variant.resolve",
            reason="The rsID has no coordinates in the installed sources, so the genome was not read at its position.",
            query_scope=query_scope,
            personal_context=personal_context,
            coverage=coverage,
            observations=observations,
            next_actions=next_actions,
            guidance=["rsid_position_not_read:fetch_rsid_coordinates_then_read_the_genome_by_position"],
        )
    if has_sample or has_public or has_support:
        return _env.evidence_present(
            operation="variant.resolve",
            query_scope=query_scope,
            personal_context=personal_context,
            coverage=coverage,
            observations=observations,
            answer_readiness=_env.SCOPED_ANSWER_ONLY,
            guidance=guidance,
            next_actions=next_actions,
        )
    return _env.empty_consulted_scope(
        operation="variant.resolve",
        query_scope=query_scope,
        personal_context=personal_context,
        coverage=coverage,
        observations=observations,
        next_actions=next_actions,
    )


def _public_record_count(public_context: JsonObject) -> int:
    keys = ("clinvar_by_rsid", "clinvar_by_allele", "clinvar_by_locus", "population_frequencies", "reviewed_research")
    return sum(len(public_context.get(key) or []) for key in keys)
