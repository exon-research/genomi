from __future__ import annotations

from collections.abc import Callable
from typing import Any

JsonObject = dict[str, Any]
OperationHandler = Callable[[JsonObject], JsonObject]


class OperationError(ValueError):
    """A structured operation failure.

    ``details`` carries the case-specific facts a host needs to correct the
    call (valid identifiers, candidate inputs, ``next_actions``). They are
    emitted beside ``error``/``message`` so the host never has to guess a
    replacement value from prose.
    """

    def __init__(self, code: str, message: str, *, details: JsonObject | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details: JsonObject = dict(details or {})

    def to_job_error(self) -> JsonObject:
        error: JsonObject = {"code": self.code, "message": self.message}
        if self.details:
            error["details"] = self.details
        return error

    @classmethod
    def from_job_error(cls, error: JsonObject, *, default_code: str, default_message: str) -> OperationError:
        details = error.get("details")
        return cls(
            str(error.get("code") or default_code),
            str(error.get("message") or default_message),
            details=details if isinstance(details, dict) else None,
        )

    def to_json(self, *, operation: str | None = None) -> JsonObject:
        status = str(self.code or "error").lower()
        payload: JsonObject = {
            **self.details,
            "error": self.code,
            "message": self.message,
            "status": status,
        }
        next_actions = payload.pop("next_actions", None)
        try:
            from ...evidence import envelope as _env

            payload["evidence_envelope"] = _env.derive_default_envelope(
                self.details.get("dispatched_tool") or operation or "operation_error",
                {
                    "status": status,
                    "message": self.message,
                    "next_actions": next_actions,
                    "missing_required_params": payload.get("missing_required_params"),
                },
            )
        except Exception:
            # Error rendering must never obscure the original operation error.
            pass
        return payload
