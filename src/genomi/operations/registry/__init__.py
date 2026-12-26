"""Operation metadata and dispatch. Capability implementations load on use."""

from .catalog_meta import (
    CAPABILITY_ENTRY_OPERATION_NAMES,
    CAPABILITY_ENTRY_OPERATIONS,
    CAPABILITY_METADATA,
    CAPABILITY_ORDER,
    DIRECT_CAPABILITIES,
    EVIDENCE_PRODUCING_OPERATIONS,
    JOURNAL_ENTRY_TYPES,
    LOCAL_SOURCE_DEPENDENCIES,
    NAMESPACE_ORDER,
    TOOL_CATALOG,
    TOOL_CATALOG_OPERATIONS,
    WRITE_OPERATIONS,
)
from .coerce import defaults_applied_for_call
from .errors import JsonObject, OperationError, OperationHandler
from .model import Operation
from .table import (
    OPERATIONS,
    all_operations,
    call_operation,
    get_operation,
    list_operations,
    load_params,
    operation_discovery_payload,
)
from .validation import require_params_in_input_schema
