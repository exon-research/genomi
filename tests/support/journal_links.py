"""Evidence links for journal tests."""

from __future__ import annotations

from genomi.capabilities.variant.variant_lookup.clinvar_revision import receipt_digest
from genomi.operations.registry.table import _read_the_genome, get_operation
from genomi.runtime.context.session_calls import approved_call_scope, record_completed_call


def ran(operation: str, evidence_id: str | None = None, **params) -> dict:
    """A link to a call on this chat's record of completed calls, without running the operation."""
    params = params or {"query": evidence_id or operation}
    result = {"status": "completed", "operation": operation}
    try:
        read = _read_the_genome(get_operation(operation), result)
    except Exception:  # noqa: BLE001 - a name no operation has reads no genome
        read = False
    agi = approved_call_scope() if read else None
    reading = receipt_digest(params, result) if agi and operation == "variant.resolve" else None
    record_completed_call(operation, params, result, agi=agi, clinvar_digest=reading)
    return {"operation": operation, "params": params, **({"evidence_id": evidence_id} if evidence_id else {})}
