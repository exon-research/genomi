"""Computational effect predictions for variants no catalogue covers.

A prediction is a model's output for a variant, not a clinical
classification. Every record names the models that scored it, and a variant
type a model does not cover is reported as out of that model's scope, never as
a low score.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ....active_genome_index.snv_observations import canonical_nuclear_chrom
from ....evidence import envelope as _env
from ....runtime.libraries import manager as library_manager
from ...gnomad import gene_constraint
from ....runtime.libraries.registry import ATLAS_API_ID
from . import atlas_api, avi_source, ensembl_vep
from .models import (
    ALPHAGENOME_AVI,
    ALPHAGENOME_AVI_LIBRARY,
    ALPHAMISSENSE,
    ALPHAMISSENSE_CLASS_NAMES,
    LOFTEE,
    LOFTEE_CLASS_NAMES,
    VARIANT_MODEL_SCOPES,
    avi_model_declaration,
    model_declarations,
    model_in_scope,
)

JsonObject = dict[str, Any]

FETCH_EFFECT_PREDICTIONS_OPERATION = "variant.fetch_effect_predictions"
SUPPORTED_GENOME_BUILDS = tuple(ensembl_vep.LIBRARY_BY_GENOME_BUILD)
MAX_VARIANTS_PER_CALL = 50
MAX_ALLELE_LENGTH = 200

DATA_RETURNED = "data_returned"
IN_SCOPE_EMPTY = "in_scope_empty"
OUT_OF_SCOPE = "out_of_scope_for_input"
SOURCE_UNAVAILABLE = "source_unavailable"

PREDICTION_GUIDANCE = "computational_prediction:do_not_report_as_clinical_classification"
OUTSIDE_MODEL_SCOPE_GUIDANCE = "variant_outside_model_scope:do_not_read_missing_prediction_as_benign"
NOT_IN_SOURCE_GUIDANCE = "prediction_not_in_source:do_not_read_missing_prediction_as_benign"
SOURCE_UNAVAILABLE_GUIDANCE = "source_unavailable:retry_or_use_alternate_source"

_RSID_RE = re.compile(r"rs[1-9][0-9]*")
_NUCLEOTIDES_RE = re.compile(r"[ACGT]+")
_ALLELE_KEYS = ("chrom", "pos", "ref", "alt")


class VariantInputError(ValueError):
    """The variants or genome build cannot be read as a prediction request."""

    def __init__(self, message: str, *, details: JsonObject) -> None:
        super().__init__(message)
        self.details = details


def fetch_effect_predictions(
    variants: object, *, genome_build: str, timeout: int = 60, source: str = "standard"
) -> JsonObject:
    """Predictions for up to ``MAX_VARIANTS_PER_CALL`` variants on one genome build.

    Each variant is ``{"rsid": ...}`` or ``{"chrom": ..., "pos": ..., "ref": ...,
    "alt": ...}``. ``variant_predictions`` holds one record per alternate
    allele, in input order.
    """

    if genome_build not in SUPPORTED_GENOME_BUILDS:
        raise VariantInputError(
            "genome_build is outside the builds the prediction sources serve",
            details={"genome_build": genome_build, "supported_genome_builds": list(SUPPORTED_GENOME_BUILDS)},
        )
    inputs = parse_variant_inputs(variants)
    vep_library = ensembl_vep.LIBRARY_BY_GENOME_BUILD[genome_build]
    query_scope = {"variants": [item["given"] for item in inputs], "genome_build": genome_build}

    if source in ("local_avi", "public_atlas_api"):
        return _avi_only(inputs, {**query_scope, "source": source}, timeout)
    if source != "standard":
        raise VariantInputError("Unknown prediction source", details={"source": source})
    refused: dict[int, JsonObject] = {}
    readable: list[tuple[int, JsonObject]] = []
    for index, item in enumerate(inputs):
        if "rsid" in item:
            continue
        reason = _unsupported_allele_reason(item)
        if reason:
            refused[index] = _refused_record(item, reason)
        else:
            readable.append((index, item))
    rsids = [item["rsid"] for item in inputs if "rsid" in item]

    try:
        reference = ensembl_vep.fetch_reference_alleles(
            [_reference_region(item) for _, item in readable], genome_build=genome_build, timeout=timeout
        )
        matching: list[JsonObject] = []
        for index, item in readable:
            reference_allele = reference.get(_reference_region(item))
            if reference_allele == item["ref"]:
                matching.append(item)
            else:
                refused[index] = _refused_record(item, "reference_allele_mismatch", reference_allele=reference_allele)
        allele_records = ensembl_vep.annotate_alleles(
            [_vcf_line(item) for item in matching], genome_build=genome_build, timeout=timeout
        )
        rsid_records = ensembl_vep.annotate_rsids(rsids, genome_build=genome_build, timeout=timeout)
    except ensembl_vep.EnsemblUnavailableError as exc:
        return _source_unavailable_result(
            query_scope=query_scope, genome_build=genome_build, vep_library=vep_library, http_status=exc.http_status
        )

    records = _prediction_records(inputs, refused=refused, allele_records=allele_records, rsid_records=rsid_records)
    consulted = [vep_library] if readable or rsids else []
    unavailable: list[str] = []
    constraint_states = _attach_gene_constraint(records, genome_build=genome_build, timeout=timeout)
    if constraint_states.intersection({DATA_RETURNED, IN_SCOPE_EMPTY}):
        consulted.append(gene_constraint.LIBRARY)
    if SOURCE_UNAVAILABLE in constraint_states:
        unavailable.append(gene_constraint.LIBRARY)

    models = model_declarations(genome_build=genome_build, vep_library=vep_library)
    avi_version = _attach_local_avi(records, genome_build=genome_build)
    if avi_version is not None:
        consulted.append(ALPHAGENOME_AVI_LIBRARY)
        models.append(avi_model_declaration(version=avi_version))

    states = [record["coverage_state"] for record in records]
    coverage_state = next(state for state in (DATA_RETURNED, IN_SCOPE_EMPTY, OUT_OF_SCOPE) if state in states)
    result: JsonObject = {
        "status": "completed",
        "coverage_state": coverage_state,
        "evidence_kind": "computational_prediction",
        "genome_build": genome_build,
        "models": models,
        "variant_predictions": records,
    }
    release = ensembl_vep.fetch_release(genome_build) if vep_library in consulted else None
    if release is not None:
        result["ensembl_release"] = release
    result["evidence_envelope"] = _envelope(
        records,
        coverage_state=coverage_state,
        query_scope=query_scope,
        coverage={"consulted_sources": consulted, "unavailable_sources": unavailable},
        variant_count=len(inputs),
    )
    return result


def parse_variant_inputs(variants: object) -> list[JsonObject]:
    """Normalized inputs, each keeping the variant as the caller ``given`` it."""

    if not isinstance(variants, list) or not 1 <= len(variants) <= MAX_VARIANTS_PER_CALL:
        raise VariantInputError(
            f"variants must be a list of 1 to {MAX_VARIANTS_PER_CALL} variants",
            details={"max_variants": MAX_VARIANTS_PER_CALL},
        )
    inputs: list[JsonObject] = []
    seen: set[tuple[object, ...]] = set()
    for index, variant in enumerate(variants):
        item = _parse_variant(variant, index)
        key = tuple(item.get(name) for name in ("rsid", *_ALLELE_KEYS))
        if key not in seen:
            seen.add(key)
            inputs.append(item)
    return inputs


def _parse_variant(variant: object, index: int) -> JsonObject:
    accepted = {"accepted_variant_forms": [["rsid"], list(_ALLELE_KEYS)], "variant_index": index}
    if not isinstance(variant, dict):
        raise VariantInputError("each variant must be an object", details=accepted)
    keys = set(variant)
    if keys == {"rsid"}:
        rsid = str(variant["rsid"]).strip().lower()
        if not _RSID_RE.fullmatch(rsid):
            raise VariantInputError("rsid must be a dbSNP identifier such as rs429358", details=accepted)
        return {"given": dict(variant), "rsid": rsid}
    if keys == set(_ALLELE_KEYS):
        pos = variant["pos"]
        if isinstance(pos, bool) or not isinstance(pos, int) or pos < 1:
            raise VariantInputError("pos must be a positive integer", details=accepted)
        chrom = re.sub(r"^chr", "", str(variant["chrom"]).strip(), flags=re.IGNORECASE).upper()
        return {
            "given": dict(variant),
            "chrom": "MT" if chrom == "M" else chrom,
            "pos": pos,
            "ref": str(variant["ref"]).strip().upper(),
            "alt": str(variant["alt"]).strip().upper(),
        }
    raise VariantInputError("each variant must carry rsid alone, or chrom, pos, ref and alt", details=accepted)


def _unsupported_allele_reason(item: JsonObject) -> str | None:
    if item["chrom"] not in ensembl_vep.PRIMARY_CHROMOSOMES:
        return "chromosome_outside_primary_assembly"
    for allele in (item["ref"], item["alt"]):
        if not _NUCLEOTIDES_RE.fullmatch(allele) or len(allele) > MAX_ALLELE_LENGTH:
            return "allele_not_a_short_nucleotide_sequence"
    if item["ref"] == item["alt"]:
        return "alternate_allele_equals_reference"
    return None


def _refused_record(item: JsonObject, reason: str, *, reference_allele: str | None = None) -> JsonObject:
    record: JsonObject = {"input": item["given"], "coverage_state": OUT_OF_SCOPE, "reason": reason}
    if reference_allele:
        record["reference_allele"] = reference_allele
    return record


def _reference_region(item: JsonObject) -> tuple[str, int, int]:
    return (item["chrom"], item["pos"], item["pos"] + len(item["ref"]) - 1)


def _vcf_line(item: JsonObject) -> str:
    return f"{item['chrom']} {item['pos']} . {item['ref']} {item['alt']} . . ."


def _prediction_records(
    inputs: list[JsonObject],
    *,
    refused: dict[int, JsonObject],
    allele_records: list[JsonObject],
    rsid_records: list[JsonObject],
) -> list[JsonObject]:
    by_vcf_line = {str(record.get("input")): record for record in allele_records}
    by_rsid: dict[str, list[JsonObject]] = {}
    for record in rsid_records:
        if str(record.get("seq_region_name")) in ensembl_vep.PRIMARY_CHROMOSOMES:
            by_rsid.setdefault(str(record.get("input")).lower(), []).append(record)

    records: list[JsonObject] = []
    for index, item in enumerate(inputs):
        if index in refused:
            records.append(refused[index])
            continue
        if "rsid" in item:
            entries = [
                entry
                for record in by_rsid.get(item["rsid"], [])
                for entry in ensembl_vep.allele_consequences(record)
            ]
        else:
            # The caller's own allele spelling is kept so the record joins back to its callset.
            entries = [
                {**entry, **{key: item[key] for key in _ALLELE_KEYS}}
                for entry in ensembl_vep.allele_consequences(by_vcf_line.get(_vcf_line(item)) or {})[:1]
            ]
        if not entries:
            records.append(
                {"input": item["given"], "coverage_state": IN_SCOPE_EMPTY, "reason": "variant_not_annotated_by_source"}
            )
        records.extend(_prediction_record(item["given"], entry) for entry in entries)
    return records


def _prediction_record(given: JsonObject, entry: JsonObject) -> JsonObject:
    consequence = entry["consequence"]
    terms = [str(term) for term in entry["consequence_terms"] if term]
    in_scope = {
        model: model_in_scope(model, consequence_terms=terms, variant_class=entry["variant_class"])
        for model in VARIANT_MODEL_SCOPES
    }
    predictions = {
        ALPHAMISSENSE: _alphamissense_prediction(consequence) if in_scope[ALPHAMISSENSE] else {"coverage_state": OUT_OF_SCOPE},
        LOFTEE: _loftee_prediction(consequence) if in_scope[LOFTEE] else {"coverage_state": OUT_OF_SCOPE},
    }
    states = {prediction["coverage_state"] for prediction in predictions.values()}
    record: JsonObject = {"input": given}
    if DATA_RETURNED in states:
        record["coverage_state"] = DATA_RETURNED
    elif IN_SCOPE_EMPTY in states:
        record.update(coverage_state=IN_SCOPE_EMPTY, reason="prediction_missing_from_source")
    else:
        record.update(coverage_state=OUT_OF_SCOPE, reason="variant_type_outside_every_model_scope")
    if consequence.get("mane_select"):
        transcript_basis = "mane_select"
    elif consequence.get("canonical"):
        transcript_basis = "ensembl_canonical"
    else:
        transcript_basis = "other_transcript"
    record.update(
        {
            "chrom": entry["chrom"],
            "pos": entry["pos"],
            "ref": entry["ref"],
            "alt": entry["alt"],
            "variant_class": entry["variant_class"],
            "consequence_terms": terms,
            "gene_symbol": consequence.get("gene_symbol"),
            "gene_id": consequence.get("gene_id"),
            "transcript_id": consequence.get("transcript_id"),
            "transcript_basis": transcript_basis if consequence.get("transcript_id") else None,
            "hgvsc": consequence.get("hgvsc"),
            "hgvsp": consequence.get("hgvsp"),
            "predictions": predictions,
        }
    )
    # Constraint describes the gene, so it is reported only beside a variant
    # that a variant-effect model covers.
    if any(in_scope.values()) and record["gene_id"]:
        record["gene_constraint"] = {"coverage_state": SOURCE_UNAVAILABLE}
    return {key: value for key, value in record.items() if value is not None}


def _alphamissense_prediction(consequence: JsonObject) -> JsonObject:
    scored = consequence.get("alphamissense") or {}
    score = scored.get("am_pathogenicity")
    if not isinstance(score, (int, float)) or isinstance(score, bool):
        return {"coverage_state": IN_SCOPE_EMPTY}
    label = str(scored.get("am_class") or "")
    return {"coverage_state": DATA_RETURNED, "score": score, "class": ALPHAMISSENSE_CLASS_NAMES.get(label, label)}


def _loftee_prediction(consequence: JsonObject) -> JsonObject:
    call = str(consequence.get("lof") or "")
    if not call:
        return {"coverage_state": IN_SCOPE_EMPTY}
    prediction: JsonObject = {"coverage_state": DATA_RETURNED, "class": LOFTEE_CLASS_NAMES.get(call, call)}
    for field, source_field in (("failed_filters", "lof_filter"), ("flags", "lof_flags")):
        codes = [code for code in re.split(r"[,&]", str(consequence.get(source_field) or "")) if code]
        if codes:
            prediction[field] = codes
    return prediction


def _attach_gene_constraint(records: list[JsonObject], *, genome_build: str, timeout: int) -> set[str]:
    """Fill each record's constraint and report both readable and unavailable genes."""

    targets = [record for record in records if "gene_constraint" in record]
    if not targets:
        return set()
    try:
        constraint = gene_constraint.fetch_gene_constraint(
            [record["gene_id"] for record in targets], genome_build=genome_build, timeout=timeout
        )
    except gene_constraint.GeneConstraintUnavailableError:
        return {SOURCE_UNAVAILABLE}
    for record in targets:
        record["gene_constraint"] = dict(constraint.get(record["gene_id"], record["gene_constraint"]))
    return {record["gene_constraint"]["coverage_state"] for record in targets}


def _avi_only(inputs: list[JsonObject], scope: JsonObject, timeout: int) -> JsonObject:
    online = scope["source"] == "public_atlas_api"
    library = ATLAS_API_ID if online else ALPHAGENOME_AVI_LIBRARY
    build = scope["genome_build"]
    records, targets = [], {}
    for item in inputs:
        chrom = canonical_nuclear_chrom(item.get("chrom", ""))
        if (build != "GRCh38" or not chrom or _unsupported_allele_reason(item)
                or len(item["ref"]) != 1 or len(item["alt"]) != 1):
            records.append(_refused_record(item, "requires_grch38_nuclear_snv_coordinates"))
            continue
        target = (chrom, item["pos"], item["ref"], item["alt"])
        targets[len(records)] = target
        records.append({"input": item["given"], **{key: item[key] for key in _ALLELE_KEYS}})

    version = "live" if online else None
    if targets:
        if online:
            try:
                scores = atlas_api.fetch(list(targets.values()), timeout)
            except atlas_api.AtlasUnavailable as exc:
                return {
                    "status": SOURCE_UNAVAILABLE, "reason": str(exc),
                    "evidence_envelope": _env.not_assessed(
                        operation=FETCH_EFFECT_PREDICTIONS_OPERATION, reason=str(exc), query_scope=scope,
                        coverage={"unavailable_sources": [library]}, guidance=[SOURCE_UNAVAILABLE_GUIDANCE],
                    ),
                }
        else:
            status = library_manager.status(library)
            if not status["installed"]:
                missing = library_manager.missing_request(
                    library, intent="looking up local AVI scores", operation=FETCH_EFFECT_PREDICTIONS_OPERATION
                )
                missing["evidence_envelope"] = _env.missing_library(
                    operation=FETCH_EFFECT_PREDICTIONS_OPERATION, library=library,
                    library_status_payload=missing["missing_library"], query_scope=scope,
                    intent=missing["intent"], guidance=["blocked_missing_library:ask_user_to_install"],
                )
                return missing
            path = Path(status["required_paths"][0])
            version = avi_source.avi_source_identity(path)["version"]
            scores = avi_source.lookup_avi_alleles(path, list(targets.values()))
        for index, target in targets.items():
            hit = scores.get(target)
            state = DATA_RETURNED if hit else IN_SCOPE_EMPTY
            records[index].update(coverage_state=state, predictions={ALPHAGENOME_AVI: {
                "coverage_state": state, **({"raw_score": hit.raw_score, "phred": hit.phred} if hit else {}),
            }})
    states = {row["coverage_state"] for row in records}
    state = next(value for value in (DATA_RETURNED, IN_SCOPE_EMPTY, OUT_OF_SCOPE) if value in states)
    return {
        "status": OUT_OF_SCOPE if state == OUT_OF_SCOPE else "completed",
        "coverage_state": state, "evidence_kind": "computational_prediction", "genome_build": build,
        "models": [avi_model_declaration(version=version, source=library)] if targets else [],
        "variant_predictions": records,
        "evidence_envelope": _envelope(
            records, coverage_state=state, query_scope=scope, variant_count=len(inputs),
            coverage={"consulted_sources": [library] if targets else [], "unavailable_sources": []},
        ),
    }


def _attach_local_avi(records: list[JsonObject], *, genome_build: str) -> str | None:
    """Attach locally installed GRCh38 AlphaGenome AVI scores when available; returns release version or None."""
    if genome_build != "GRCh38":
        return None
    status = library_manager.status(ALPHAGENOME_AVI_LIBRARY)
    if not status.get("installed"):
        return None
    avi_path = Path(str(status["required_paths"][0]))
    if not avi_path.is_file():
        return None

    candidate_alleles: list[tuple[str, int, str, str]] = []
    for record in records:
        if "predictions" not in record:
            continue
        chrom = canonical_nuclear_chrom(str(record.get("chrom") or ""))
        ref = str(record.get("ref") or "").upper()
        alt = str(record.get("alt") or "").upper()
        pos = record.get("pos")
        if chrom and isinstance(pos, int) and len(ref) == 1 and len(alt) == 1 and ref != alt:
            candidate_alleles.append((chrom, pos, ref, alt))

    source_meta = avi_source.avi_source_identity(avi_path)
    scores = avi_source.lookup_avi_alleles(avi_path, candidate_alleles) if candidate_alleles else {}

    for record in records:
        preds = record.get("predictions")
        if not isinstance(preds, dict):
            continue
        chrom = canonical_nuclear_chrom(str(record.get("chrom") or ""))
        ref = str(record.get("ref") or "").upper()
        alt = str(record.get("alt") or "").upper()
        pos = record.get("pos")
        if chrom and isinstance(pos, int) and len(ref) == 1 and len(alt) == 1 and ref != alt:
            hit = scores.get((chrom, pos, ref, alt))
            if hit is not None:
                preds[ALPHAGENOME_AVI] = {
                    "coverage_state": DATA_RETURNED,
                    "raw_score": round(hit.raw_score, 6),
                    "phred": round(hit.phred, 4),
                }
            else:
                preds[ALPHAGENOME_AVI] = {"coverage_state": IN_SCOPE_EMPTY}
        else:
            preds[ALPHAGENOME_AVI] = {"coverage_state": OUT_OF_SCOPE}

        states = {prediction["coverage_state"] for prediction in preds.values()}
        if DATA_RETURNED in states:
            record["coverage_state"] = DATA_RETURNED
            record.pop("reason", None)
        elif IN_SCOPE_EMPTY in states and record.get("coverage_state") == OUT_OF_SCOPE:
            record["coverage_state"] = IN_SCOPE_EMPTY
            record["reason"] = "prediction_missing_from_source"

    return str(source_meta["version"])


def _envelope(
    records: list[JsonObject],
    *,
    coverage_state: str,
    query_scope: JsonObject,
    coverage: JsonObject,
    variant_count: int,
) -> JsonObject:
    states = [record["coverage_state"] for record in records]
    observations = {
        "variant_count": variant_count,
        "prediction_record_count": len(records),
        **{f"{state}_count": states.count(state) for state in (DATA_RETURNED, IN_SCOPE_EMPTY, OUT_OF_SCOPE)},
    }
    guidance_by_state = {
        DATA_RETURNED: PREDICTION_GUIDANCE,
        IN_SCOPE_EMPTY: NOT_IN_SOURCE_GUIDANCE,
        OUT_OF_SCOPE: OUTSIDE_MODEL_SCOPE_GUIDANCE,
    }
    guidance = [code for state, code in guidance_by_state.items() if state in states]
    if any(
        isinstance(record.get("predictions"), dict)
        and (record["predictions"].get(ALPHAGENOME_AVI) or {}).get("coverage_state") == DATA_RETURNED
        for record in records
    ):
        guidance.append("composite_prediction_model:do_not_double_count_dependent_sources")
    next_actions: list[JsonObject] = []
    mismatched = [record["input"] for record in records if record.get("reason") == "reference_allele_mismatch"]
    if mismatched:
        next_actions.append({"action": "confirm_genome_build_and_alleles", "variants": mismatched})
    if coverage["unavailable_sources"]:
        guidance.append(SOURCE_UNAVAILABLE_GUIDANCE)
        next_actions.append({"action": "retry_or_use_alternate_source", "sources": coverage["unavailable_sources"]})
    shared = {
        "operation": FETCH_EFFECT_PREDICTIONS_OPERATION,
        "query_scope": query_scope,
        "coverage": coverage,
        "observations": observations,
        "guidance": guidance,
        "next_actions": next_actions,
    }
    if coverage_state == DATA_RETURNED:
        return _env.evidence_present(answer_readiness=_env.SCOPED_ANSWER_ONLY, **shared)
    if coverage_state == IN_SCOPE_EMPTY:
        return _env.empty_consulted_scope(requires_for_true_negative=[_env.REQ_CLINICAL_CONFIRMATION], **shared)
    return _env.not_assessed(reason="no prediction model covers the supplied variants", **shared)


def _source_unavailable_result(
    *, query_scope: JsonObject, genome_build: str, vep_library: str, http_status: int | None
) -> JsonObject:
    return {
        "status": SOURCE_UNAVAILABLE,
        "evidence_kind": "computational_prediction",
        "genome_build": genome_build,
        "evidence_envelope": _env.not_assessed(
            operation=FETCH_EFFECT_PREDICTIONS_OPERATION,
            reason="the Ensembl Variant Effect Predictor service did not return a usable response",
            query_scope=query_scope,
            coverage={"unavailable_sources": [vep_library]},
            observations={"status": SOURCE_UNAVAILABLE, "http_status": http_status},
            guidance=[SOURCE_UNAVAILABLE_GUIDANCE],
            next_actions=[{"action": "retry_or_use_alternate_source"}],
        ),
    }
