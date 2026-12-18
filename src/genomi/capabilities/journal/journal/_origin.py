"""Whether an evidence link names evidence Genomi produced.

A link names any operation the host chooses. Only a link that names a
registered Genomi operation outside the journal counts as Genomi evidence.
Anything else is work the host supplied, such as a model it ran itself, and
is recorded as that. A journal entry rests on other entries by citing them.
"""

from __future__ import annotations


def is_genomi_operation(operation: object) -> bool:
    from ....operations.registry.table import _OPERATION_BY_NAME

    registered = _OPERATION_BY_NAME.get(str(operation))
    return registered is not None and registered.area != "journal"
