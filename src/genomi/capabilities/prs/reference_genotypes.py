"""Reference-panel genotypes for one imported score.

A score is compared with reference samples scored on the same variants. Those
genotypes come from the public 1000 Genomes 30x panel and are kept per score by
the library manager. This module turns an imported score into panel requests
(lifting GRCh37 scores onto the panel's GRCh38 coordinates) and reports the
import. It reads public data only; no Active Genome Index is involved.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from ...evidence import envelope as evidence_envelope
from ...runtime.libraries import manager as library_manager
from ...runtime.libraries import reference_genotypes as panel_genotypes
from ...runtime.liftover import liftover_preflight
from . import actions, harmonize, score_builds, scoring_files

JsonObject = dict[str, Any]
OPERATION = "prs.import_reference_genotypes"


def import_reference_genotypes(
    *,
    pgs_id: str | None = None,
    score_dir: str | Path | None = None,
    genome_build: str = "GRCh38",
) -> JsonObject:
    normalized_build = score_builds.normalize_build(genome_build)
    cache = scoring_files.load_score(pgs_id=pgs_id, score_dir=score_dir, genome_build=normalized_build)
    if cache.get("status") != "installed":
        return dict(cache)
    score_manifest = cache["manifest"]
    score_id = str(score_manifest.get("pgs_id") or pgs_id or "")
    score_build = score_builds.normalize_build(str(score_manifest.get("genome_build") or normalized_build))
    variants = cache["variants"]
    if len(variants) > panel_genotypes.VARIANT_LIMIT:
        return _outside_retrieval_limit(score_id, score_build, len(variants))
    retry = actions.reference_import(score_id, score_build, requires_score_dir=cache["requires_score_dir"])
    retry["action"] = "retry_import_reference_genotypes"
    inputs = _panel_inputs(variants, score_build=score_build, score_id=score_id, operation=OPERATION)
    if isinstance(inputs, dict):
        return {**inputs, "next_actions": [retry]}
    digest, requests = inputs
    panel = {
        "score_id": score_id, "genome_build": score_build, "variants_digest": digest,
        "requires_score_dir": cache["requires_score_dir"],
    }
    state = library_manager.prs_reference_genotypes_status(**panel)
    if state["installed"]:
        manifest = panel_genotypes.manifest(score_id, score_build, variants_digest=digest)
        return _import_result("already_installed", score_id, score_build, manifest)

    try:
        manifest = library_manager.materialize_prs_reference_genotypes(**panel, requests=requests)
    except panel_genotypes.PanelSourceUnavailable as exc:
        progress = library_manager.prs_reference_genotypes_status(**panel).get("progress")
        return {
            "status": "source_unavailable",
            "pgs_id": score_id,
            "genome_build": score_build,
            "source_status": {"source": exc.source, "error": exc.message},
            "reference_panel": panel_genotypes.panel_summary(),
            "progress": progress,
            "next_actions": [{**retry, "resumes_from_stored_progress": True}],
        }
    return _import_result("completed", score_id, score_build, manifest)


def variants_digest(variants: list[JsonObject]) -> str:
    """Identity of a score's variant rows; a cache built for other rows is stale."""

    digest = hashlib.sha256(panel_genotypes.PANEL_ID.encode("utf-8"))
    for variant in variants:
        digest.update(
            "\t".join(
                [
                    str(variant.get("variant_index")),
                    str(variant.get("chrom")),
                    str(variant.get("pos")),
                    str(variant.get("effect_allele") or ""),
                    str(variant.get("other_allele") or ""),
                ]
            ).encode("utf-8")
        )
        digest.update(b"\n")
    return digest.hexdigest()


def reference_summary(manifest: JsonObject) -> JsonObject:
    """Counts of one score's cached reference genotypes, without local paths."""

    return {
        **panel_genotypes.panel_summary(),
        "sample_count": manifest.get("sample_count"),
        "score_variant_count": manifest.get("requested_variant_count"),
        "found_variant_count": manifest.get("found_variant_count"),
        "not_in_panel_variant_count": manifest.get("not_in_panel_variant_count"),
        "outside_panel_scope_variant_count": manifest.get("outside_panel_scope_variant_count"),
        "fetched_at": manifest.get("completed_at"),
    }


def _panel_inputs(
    variants: list[JsonObject],
    *,
    score_build: str,
    score_id: str,
    operation: str,
) -> tuple[str, list[panel_genotypes.VariantRequest]] | JsonObject:
    """Bind cache lookup and import to the same mapped sites, including dropped rows."""
    panel_build = panel_genotypes.PANEL_GENOME_BUILD
    located: dict[int, JsonObject] = {int(variant["variant_index"]): variant for variant in variants}
    if score_build != panel_build:
        preflight = liftover_preflight(
            score_build,
            panel_build,
            operation=operation,
            intent=(
                f"lifting {score_id} score variants from {score_build} to {panel_build}, "
                "the genome build of the 1000 Genomes reference panel"
            ),
            genome_build=score_build,
        )
        if preflight.get("status") != "available":
            return {**preflight, "pgs_id": score_id, "score_genome_build": score_build}
        lifted = harmonize.lift_score_variants(variants, source_build=score_build, target_build=panel_build)
        located = {int(variant["variant_index"]): variant for variant in lifted["lifted"]}
    requests: list[panel_genotypes.VariantRequest] = []
    for variant in variants:
        index = int(variant["variant_index"])
        on_panel = located.get(index)
        requests.append(
            panel_genotypes.VariantRequest(
                variant_index=index,
                chrom=str(on_panel["chrom"]) if on_panel else None,
                pos=int(on_panel["pos"]) if on_panel else None,
                effect_allele=str(variant["effect_allele"]),
                other_allele=str(variant.get("other_allele") or "") or None,
            )
        )
    digest = variants_digest(variants)
    if score_build != panel_build:
        # A changed chain can move a site or make it ambiguous. Reuse a
        # cross-build result only if the actual requests are still identical.
        mapped = hashlib.sha256(digest.encode("ascii"))
        for request in requests:
            mapped.update(f"{request.variant_index}\t{request.chrom}\t{request.pos}\n".encode())
        digest = mapped.hexdigest()
    return digest, requests


def _import_result(status: str, score_id: str, score_build: str, manifest: JsonObject) -> JsonObject:
    found = int(manifest.get("found_variant_count") or 0)
    return {
        "status": status,
        "coverage_state": "data_returned" if found else "in_scope_empty",
        "pgs_id": score_id,
        "genome_build": score_build,
        "reference_genotypes": reference_summary(manifest),
        "next_actions": [{"action": "repeat_original_score_calculation"}],
    }


def _outside_retrieval_limit(score_id: str, score_build: str, variant_count: int) -> JsonObject:
    result: JsonObject = {
        "status": "out_of_scope_for_input",
        "coverage_state": "out_of_scope_for_input",
        "pgs_id": score_id,
        "genome_build": score_build,
        "score_variant_count": variant_count,
        "reference_retrieval_variant_limit": panel_genotypes.VARIANT_LIMIT,
        "reference_panel": panel_genotypes.panel_summary(),
        "next_actions": [
            {
                "action": "choose_score_within_reference_retrieval_limit",
                "operation": "prs.search_scores",
                "reference_retrieval_variant_limit": panel_genotypes.VARIANT_LIMIT,
            }
        ],
    }
    result["evidence_envelope"] = evidence_envelope.not_assessed(
        operation=OPERATION,
        reason="score has more variants than per-score reference retrieval supports",
        query_scope={"method": "reference_panel_genotype_retrieval", "pgs_id": score_id, "genome_build": score_build},
        coverage=evidence_envelope._coverage(
            libraries=[{"library": panel_genotypes.PANEL_LIBRARY, "state": "installed"}],
        ),
        observations={
            "status": "out_of_scope_for_input",
            "score_variant_count": variant_count,
            "reference_retrieval_variant_limit": panel_genotypes.VARIANT_LIMIT,
        },
        next_actions=result["next_actions"],
        guidance=["out_of_scope_for_input:choose_score_within_reference_retrieval_limit"],
    )
    return result
