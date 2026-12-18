"""Whether an evidence link names evidence Genomi produced.

A link names any operation the host chooses. Only a link that names a
registered Genomi operation counts as Genomi evidence. Anything else is work
the host supplied, such as a model it ran itself, and is recorded as that.
"""

from __future__ import annotations


def is_genomi_operation(operation: object) -> bool:
    from ....operations.registry.table import _OPERATION_BY_NAME

    return str(operation) in _OPERATION_BY_NAME
