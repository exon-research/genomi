from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...evidence import envelope as evidence_envelope
from . import policy, projection, reference_panels, source_context

JsonObject = dict[str, Any]


def check_sample_overlap(
    agi_reader: ActiveGenomeIndexReader,
    *,
    agi_id: str,
    genome_build: str = "GRCh38",
    panel_root: str | Path | None = None,
) -> JsonObject:
    panel_or_missing = _load_panel_or_missing(genome_build, panel_root)
    if "status" in panel_or_missing:
        return panel_or_missing
    panel = panel_or_missing
    genotype_context = collect_sample_genotypes(
        agi_reader,
        genome_build=genome_build,
        panel=panel,
    )
    sample_qc = genotype_context["sample_qc"]
    result = {
        "status": sample_qc["overlap_status"],
        "personal_context": {"uses_personal_dna": True},
        "reference_panel": _reference_panel_summary(panel),
        "sample_qc": sample_qc,
        "limitations": source_context.limitations(),
        "next_actions": _overlap_next_actions(agi_id, sample_qc),
    }
    result["evidence_envelope"] = _overlap_envelope("ancestry.check_sample_overlap", result)
    return result


def _load_panel_or_missing(
    genome_build: str,
    panel_root: str | Path | None,
) -> JsonObject:
    """Load the panel that matches the sample's genome build.

    Returns the panel payload on success, or a ``panel_not_installed``
    envelope payload that the caller should propagate directly when the
    matching panel library is missing on disk.
    """

    normalized_build = _normalize_build(genome_build)
    try:
        return reference_panels.load_panel(normalized_build, panel_root)
    except (FileNotFoundError, reference_panels.PanelIntegrityError):
        invalid = reference_panels.manifest_path(normalized_build, panel_root).exists()
        return _panel_unavailable_payload(genome_build=normalized_build, invalid=invalid)


def _panel_unavailable_payload(*, genome_build: str, invalid: bool) -> JsonObject:
    from ...runtime.libraries import manager

    library = source_context.panel_library_for_build(genome_build)
    status = "invalid_reference_panel" if invalid else "panel_not_installed"
    command = manager.install_command([library])
    if invalid:
        command += " --force"
    panel_id = source_context.panel_id_for_build(genome_build)
    note = "ancestry_panel_integrity_check_failed" if invalid else (
        f"No ancestry panel is installed for the sample's {genome_build} build. "
        f"Install {library} to enable reference-panel projection for this sample."
    )
    sample_qc = {
        "genome_build": genome_build,
        "panel_marker_count": 0,
        "usable_marker_count": 0,
        "missing_marker_count": 0,
        "overlap_fraction": 0.0,
        "overlap_status": status,
        "projection_allowed": False,
        "marker_overlap_quality": "unavailable",
        "required_library": library,
        "required_panel_id": panel_id,
        "install_command": command,
        "note": note,
    }
    result = {
        "status": status,
        "personal_context": {"uses_personal_dna": True},
        "reference_panel": {
            "panel_id": panel_id,
            "title": (
                source_context.PANEL_TITLE_GRCH38
                if genome_build == "GRCh38"
                else source_context.PANEL_TITLE_GRCH37
            ),
            "library": library,
            "genome_build": genome_build,
            "installed": False,
            "source_urls": source_context.source_urls(),
        },
        "sample_qc": sample_qc,
        "limitations": source_context.limitations(),
        "next_actions": [
            {
                "action": "install_library",
                "library": library,
                "install_command": command,
                "reason": note,
            }
        ],
    }
    result["evidence_envelope"] = _overlap_envelope("ancestry.check_sample_overlap", result)
    return result


def collect_sample_genotypes(
    agi_reader: ActiveGenomeIndexReader,
    *,
    genome_build: str = "GRCh38",
    panel: JsonObject | None = None,
) -> JsonObject:
    normalized_build = _normalize_build(genome_build)
    panel_payload = panel or reference_panels.load_panel(normalized_build)
    markers = list(panel_payload["markers"])
    manifest = panel_payload.get("manifest") or {}
    dropped = int(manifest.get("dropped_marker_count", 0))
    panel_marker_count = len(markers) + dropped

    # No readiness / incompleteness handling here: open_agi gated access
    # upstream (missing / incomplete -> active_genome_index_incomplete). A
    # variants_ready index proceeds; the dispatch chokepoint stamps
    # reference_pending.
    marker_results = _marker_dosage_results(agi_reader, markers)
    dosages: dict[str, float] = {}
    missing_marker_ids: list[str] = []
    missing_marker_reasons: dict[str, int] = {}
    if dropped:
        missing_marker_reasons["liftover_dropped"] = dropped
    missing_marker_examples: list[JsonObject] = []
    for marker, marker_result in zip(markers, marker_results):
        marker_id = str(marker["marker_id"])
        if marker_result["status"] == "matched" and marker_result["ploidy"] != 2:
            marker_result = {**marker_result, "status": "missing", "reason": "unsupported_ploidy"}
        if marker_result.get("status") != "matched":
            missing_marker_ids.append(marker_id)
            reason = _ancestry_missing_reason(str(marker_result.get("reason") or "unusable_marker"))
            missing_marker_reasons[reason] = missing_marker_reasons.get(reason, 0) + 1
            if len(missing_marker_examples) < 10:
                detail = _ancestry_missing_detail(marker_result)
                missing_marker_examples.append(
                    {
                        "marker_id": marker_id,
                        "reason": reason,
                        **({"detail": detail} if detail else {}),
                    }
                )
            continue
        dosage = marker_result.get("dosage")
        if dosage is None:
            dosage = marker_result.get("effect_allele_dosage")
        if dosage is None or not math.isfinite(float(dosage)):
            missing_marker_ids.append(marker_id)
            missing_marker_reasons["nonfinite_dosage"] = missing_marker_reasons.get("nonfinite_dosage", 0) + 1
            continue
        scale = float(marker.get("scale", 1.0))
        if not math.isfinite(scale) or scale <= 0:
            missing_marker_ids.append(marker_id)
            missing_marker_reasons["invalid_marker_scale"] = missing_marker_reasons.get("invalid_marker_scale", 0) + 1
            continue
        dosages[marker_id] = float(dosage)

    usable_marker_ids = [str(marker["marker_id"]) for marker in markers if str(marker["marker_id"]) in dosages]
    usable_marker_count = len(usable_marker_ids)
    sample_qc = {
        "genome_build": normalized_build,
        "supported_genome_builds": list(reference_panels.SUPPORTED_BUILDS),
        "panel_marker_count": panel_marker_count,
        "usable_marker_count": usable_marker_count,
        "missing_marker_count": len(missing_marker_ids) + dropped,
        "missing_marker_reasons": missing_marker_reasons,
        "missing_marker_examples": missing_marker_examples,
        **policy.assess_overlap(usable_marker_count / panel_marker_count if panel_marker_count else 0.0),
    }
    scores = None
    if "unsupported_ploidy" in missing_marker_reasons:
        sample_qc.pop("note")
        sample_qc.update(
            overlap_status="outside_diploid_autosomal_scope",
            marker_overlap_quality="insufficient",
            projection_allowed=False,
        )
    elif not reference_panels.has_loading_scale(manifest, panel_payload.get("stats") or {}):
        from ...runtime.libraries import manager

        library = source_context.panel_library_for_build(normalized_build)
        sample_qc.update(
            overlap_status="reference_scale_unavailable",
            projection_allowed=False,
            required_library=library,
            install_command=manager.install_command([library]),
            note="Rebuild the lifted panel to recover the original reference score scale.",
        )
    elif markers and "loadings" in panel_payload and (sample_qc["projection_allowed"] or usable_marker_count == len(markers)):
        fitted, rank = projection.fit_components(panel_payload, dosages)
        if fitted is None:
            sample_qc.pop("note")
            sample_qc.update(
                projection_allowed=False,
                projection_rank=rank,
                projection_blocker="insufficient_component_rank",
            )
        elif sample_qc["projection_allowed"]:
            scores = fitted
    return {
        "component_scores": scores,
        "sample_qc": sample_qc,
        "dosages": dosages,
        "usable_marker_ids": usable_marker_ids,
        "missing_marker_ids": missing_marker_ids,
        "missing_marker_reasons": missing_marker_reasons,
        "missing_marker_examples": missing_marker_examples,
    }


def _marker_dosage_results(agi_reader: ActiveGenomeIndexReader, markers: list[JsonObject]) -> list[JsonObject]:
    dosage_variants = [
        {
            "variant_index": index,
            "variant_id": marker.get("marker_id"),
            "rsid": marker.get("marker_id"),
            "chrom": marker["chrom"],
            "pos": int(marker["pos"]),
            "reference_allele": str(marker["ref"]).upper(),
            "effect_allele": str(marker["alt"]).upper(),
            "other_allele": str(marker["ref"]).upper(),
            "effect_weight": 1.0,
        }
        for index, marker in enumerate(markers)
    ]
    raw_results = agi_reader.dosage_for_variants(
        dosage_variants,
        skip_ambiguous_palindromic=False,
    )
    results_by_index = {
        int(result["variant_index"]): result
        for result in raw_results
        if result.get("variant_index") is not None
    }
    return [
        results_by_index.get(
            index,
            {
                "status": "missing",
                "reason": "no_record_at_locus",
                "variant_index": index,
                "variant_id": marker.get("marker_id"),
            },
        )
        for index, marker in enumerate(markers)
    ]


def _ancestry_missing_reason(reason: str) -> str:
    return {
        "no_call": "missing_genotype",
        "filter_fail": "filtered_record",
        "genotype_allele_outside_score_alleles": "genotype_allele_outside_panel_alleles",
        "score_allele_model_not_supported_by_array_genotype": "panel_allele_model_not_supported_by_array_genotype",
        "effect_allele_not_supported_by_array_genotype": "marker_allele_not_supported_by_array_genotype",
        "effect_allele_not_in_record": "alternate_allele_mismatch",
        "other_allele_not_in_record": "reference_allele_mismatch",
    }.get(reason, reason)


def _ancestry_missing_detail(marker_result: JsonObject) -> list[JsonObject]:
    record = marker_result.get("record")
    if not isinstance(record, dict):
        return []
    detail: JsonObject = {
        "reason": _ancestry_missing_reason(str(marker_result.get("reason") or "unusable_marker")),
    }
    # A covering deletion carries its own anchor alleles. They are not
    # genotypes of the interior marker whose dosage was withheld.
    if record.get("pos") is not None and record["pos"] != marker_result.get("pos"):
        return [{**detail, "basis": "covering_span", "pos": record["pos"]}]
    basis = _record_basis(record)
    if basis:
        detail["basis"] = basis
    if record.get("observed_alleles"):
        detail["allele_bases"] = record["observed_alleles"]
    return [detail]


def _record_basis(record: JsonObject) -> str | None:
    record_kind = str(record.get("record_kind") or "")
    if record_kind.startswith("array_"):
        return "consumer_array"
    if record_kind == "reference_block":
        return "reference_block"
    if record_kind == "variant_call":
        return "exact_genotype"
    return None


def _overlap_next_actions(agi_id: str, sample_qc: JsonObject) -> list[JsonObject]:
    status = str(sample_qc.get("overlap_status") or "")
    if status in {"panel_not_installed", "reference_scale_unavailable"}:
        return [
            {
                "action": "install_library",
                "library": sample_qc.get("required_library"),
                "install_command": sample_qc.get("install_command"),
                "reason": sample_qc.get("note"),
            }
        ]
    if status == "active_genome_index_incomplete":
        return [{"action": "parse_source", "operation": "genomi.parse_source"}]
    if status == "outside_diploid_autosomal_scope":
        return [{"action": "use_diploid_autosomal_genotypes"}]
    if not sample_qc.get("projection_allowed"):
        return [{"action": "use_higher_overlap_index", "reason": sample_qc.get("projection_blocker") or sample_qc.get("note")}]
    return [{
        "action": "project_pca",
        "operation": "ancestry.project_pca",
        "params": policy.overlap_params(agi_id, sample_qc["genome_build"]),
    }]


def _reference_panel_summary(panel: JsonObject) -> JsonObject:
    manifest = panel.get("manifest") or {}
    stats = panel.get("stats") or {}
    genome_build = str(manifest.get("genome_build") or "GRCh38")
    try:
        title = source_context.panel_title_for_build(genome_build)
    except ValueError:
        title = str(manifest.get("title") or reference_panels.PANEL_TITLE)
    return {
        "panel_id": str(manifest.get("panel_id") or source_context.panel_id_for_build(genome_build)),
        "title": title,
        "library": str(manifest.get("library") or source_context.panel_library_for_build(genome_build)),
        "genome_build": genome_build,
        "sample_count": int(manifest.get("sample_count") or stats.get("sample_count") or len(panel.get("samples") or [])),
        "marker_count": int(manifest.get("marker_count") or stats.get("marker_count") or len(panel.get("markers") or [])),
        "component_count": int(manifest.get("component_count") or stats.get("component_count") or len(panel.get("component_names") or [])),
        "label_scope": "1000 Genomes reference-panel population labels",
        "source_urls": source_context.source_urls(),
    }


def _overlap_envelope(operation: str, result: JsonObject) -> JsonObject:
    status = str(result.get("status") or "")
    sample_qc = result.get("sample_qc") if isinstance(result.get("sample_qc"), dict) else {}
    reference_panel = result.get("reference_panel") if isinstance(result.get("reference_panel"), dict) else {}
    panel_id = str(reference_panel.get("panel_id") or reference_panels.PANEL_ID)
    panel_library = str(reference_panel.get("library") or reference_panels.PANEL_LIBRARY)
    panel_title = str(reference_panel.get("title") or reference_panels.PANEL_TITLE)
    library_state = "installed" if reference_panel.get("installed", True) else "missing"
    coverage = evidence_envelope._coverage(
        libraries=[{"library": panel_library, "state": library_state, "title": panel_title}],
        consulted_sources=["active_genome_index", panel_library],
    )
    observations = {
        "status": status,
        "panel_marker_count": sample_qc.get("panel_marker_count"),
        "usable_marker_count": sample_qc.get("usable_marker_count"),
        "missing_marker_count": sample_qc.get("missing_marker_count"),
        "overlap_fraction": sample_qc.get("overlap_fraction"),
        "marker_overlap_quality": sample_qc.get("marker_overlap_quality"),
        "projection_allowed": sample_qc.get("projection_allowed"),
    }
    if status == "completed":
        return evidence_envelope.evidence_present(
            operation=operation,
            query_scope={"method": "ancestry_marker_overlap", "reference_panel": panel_id},
            personal_context={"uses_personal_dna": True},
            coverage=coverage,
            observations=observations,
            answer_readiness=evidence_envelope.SCOPED_ANSWER_ONLY,
            next_actions=result.get("next_actions") if isinstance(result.get("next_actions"), list) else [],
            notes=[source_context.BOUNDARY_NOTE],
            guidance=["evidence_present:answer_as_marker_overlap_only"],
        )
    return evidence_envelope.not_assessed(
        operation=operation,
        reason=sample_qc.get("note") or status,
        query_scope={"method": "ancestry_marker_overlap", "reference_panel": panel_id},
        personal_context={"uses_personal_dna": True},
        coverage=coverage,
        observations=observations,
        next_actions=result.get("next_actions") if isinstance(result.get("next_actions"), list) else [],
        notes=[source_context.BOUNDARY_NOTE],
        guidance=["not_assessed:do_not_interpret_reference_similarity"],
    )


def _normalize_build(value: str | None) -> str:
    return policy.normalize_build(value, default="unknown")
