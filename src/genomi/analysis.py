"""Programmatic evidence calls for a trusted local agent in one session."""

from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
from typing import Any

from .active_genome_index.read_scope import agi_read_scope
from .interfaces.presentation import present_error, present_result
from .operations import OperationError, call_operation, require_params_in_input_schema
from .operations.registry.catalog_meta import EVIDENCE_PRODUCING_OPERATIONS

__all__ = ["analyze"]


def analyze(calls: Iterable[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Execute ordered (operation, parameters) pairs using Genomi evidence contracts.

    Schema or scope errors raise OperationError before execution. Each executed
    call returns its presented evidence or structured error. Calls can perform
    the declared I/O and persist evidence. This is synchronous and non-atomic.
    Only immutable index verification is shared, never approval or results.
    """
    requests = []
    for name, params in calls:
        if not isinstance(name, str) or name not in EVIDENCE_PRODUCING_OPERATIONS:
            raise OperationError("invalid_params", "Expected an evidence operation.")
        params = deepcopy(params)
        require_params_in_input_schema(name, params)
        requests.append((name, params))

    results = []
    with agi_read_scope():
        for name, params in requests:
            try:
                result = call_operation(name, params)
            except OperationError as exc:
                results.append(present_error(exc.to_json(operation=name)))
            else:
                results.append(present_result(name, result))
    return results
