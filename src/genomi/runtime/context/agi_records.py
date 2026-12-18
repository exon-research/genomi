from __future__ import annotations

from pathlib import Path

from ...active_genome_index.active_genome_index import active_genome_index_readiness
from .normalize import JsonObject, _normalize_agi_record, _normalize_user_record
from .storage import load_registry


def agi_metadata(run: JsonObject) -> JsonObject:
    """Selection metadata only. Never probe unapproved files for readiness."""
    metadata = {key: run[key] for key in (
        "agi_id", "agi_snapshot_id", "agi_source_format", "agi_source_kind",
        "agi_source_member", "agi_source_provider", "genome_build", "status", "updated_at",
    ) if run.get(key) is not None}
    if run.get("agi_intake_source_path"):
        metadata["intake_source"] = {
            "role": "ingestion_source_for_digitization",
            "availability": "not_checked",
        }
    return metadata


def describe_agi_record(run: JsonObject | None) -> JsonObject | None:
    if run is None:
        return None
    run = _normalize_agi_record(run)
    active_genome_index_state = _active_genome_index_state(run)
    digitized = _digitized_from_state(run, active_genome_index_state)
    path_keys = [
        "agi_intake_source_path",
        "evidence_db",
        "shared_evidence_db",
        "agi_path",
        "agi_build_path",
        "matches",
        "candidate_inventory",
        "agi_comparable_variant_export",
        "reference_fasta",
        "genotype_reference_fasta",
    ]
    availability = {
        key: Path(value).exists()
        for key in path_keys
        if (value := run.get(key))
    }
    payload = {**run, "availability": availability, "digitized": digitized}
    if active_genome_index_state is not None:
        payload["active_genome_index_readiness"] = active_genome_index_state
    from .agi_originals import placement_status
    payload["storage_mode"] = "complete" if run.get("agi_archive_sha256") else "compact"
    for name in ("agi_archive_sha256", "agi_mate_digest", "agi_intake_source_path", "agi_member_digests"):
        payload.pop(name, None)
    payload["availability"].pop("agi_intake_source_path", None)
    if run.get("agi_intake_source_path") or run.get("agi_snapshot_id"):
        payload["intake_source"] = placement_status(run)
    return payload


def list_agis(root: str | Path | None = None) -> list[JsonObject]:
    registry = load_registry(root)
    records = [agi for agi in registry.get("agis", {}).values() if isinstance(agi, dict)]
    return [
        describe_agi_record(agi) or {}
        for agi in sorted(records, key=lambda item: str(item.get("updated_at", "")), reverse=True)
    ]


def describe_user(user: JsonObject | None, *, registry: JsonObject | None = None, include_genomes: bool = True) -> JsonObject | None:
    if not isinstance(user, dict):
        return None
    normalized = _normalize_user_record(user)
    previous = normalized.get("agi_previous_ids", [])
    payload: JsonObject = {
        "user_id": normalized.get("user_id"),
        "nickname": normalized.get("nickname"),
        "default": bool(normalized.get("default")),
        "active_agi_id": normalized.get("active_agi_id"),
        "agi_ids": [key for key in normalized["agi_ids"] if key not in previous],
        **({"agi_previous_ids": previous} if previous else {}),
        "created_at": normalized.get("created_at"),
        "updated_at": normalized.get("updated_at"),
    }
    if include_genomes:
        reg = registry if registry is not None else load_registry()
        payload["active_genome_index"] = describe_agi_record(reg.get("agis", {}).get(str(normalized.get("active_agi_id") or "")))
        payload["genomes"] = [
            describe_agi_record(reg.get("agis", {}).get(str(agi_id))) or {"agi_id": str(agi_id)}
            for agi_id in payload["agi_ids"]
        ]
    return payload


def _is_digitized_agi_record(run: JsonObject) -> bool:
    return _digitized_from_state(run, _active_genome_index_state(run))


def _digitized_from_state(run: JsonObject, active_genome_index_state: JsonObject | None) -> bool:
    if str(run.get("status") or "") == "parsed":
        return bool(active_genome_index_state.get("complete")) if active_genome_index_state is not None else True
    if str(run.get("agi_source_format") or "") in {"vcf", "gvcf"}:
        return bool(active_genome_index_state and active_genome_index_state.get("complete"))
    for key in ("agi_path", "matches", "candidate_inventory"):
        value = run.get(key)
        if value and Path(str(value)).exists():
            return True
    return False


def _active_genome_index_state(run: JsonObject) -> JsonObject | None:
    agi_path = run.get("agi_path")
    if not agi_path:
        return None
    path = Path(str(agi_path))
    return active_genome_index_readiness(path)
