"""Whether an evidence link is a result Genomi produced.

A link names any operation the host chooses and may carry any pointer the host
types. A link is Genomi evidence only when it gives the parameters of a call
that returned evidence in this chat, for the genome this chat may read: the
journal then writes the digests of that call and its result onto the link
itself. Anything else is recorded as supplied by the host: a pointer with no
matched call, a model the host ran, a model installed on this machine that
Genomi ran for it, or a link another computer recorded. A journal entry rests
on other entries by citing them.
"""

from __future__ import annotations

from collections.abc import Mapping

# Written by the journal from the call it matched, never taken from the host.
CALL_DIGEST_FIELDS = ("input_digest", "output_digest")


def is_genomi_operation(operation: object) -> bool:
    """An operation whose completed call returns evidence Genomi itself retrieved or computed."""
    from ....operations.registry.catalog_meta import JOURNAL_LINKABLE_OPERATIONS

    return operation in JOURNAL_LINKABLE_OPERATIONS


def identifies_genomi_result(link: Mapping[str, object]) -> bool:
    """A link a supported claim may rest on: a call Genomi completed, with the digests the journal wrote for it."""
    return is_genomi_operation(link["operation"]) and all(link.get(field) for field in CALL_DIGEST_FIELDS)
