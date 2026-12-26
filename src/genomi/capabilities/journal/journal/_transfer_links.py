"""Keep local evidence only if the local journal holds that exact original result."""

from __future__ import annotations

from ._constants import JsonObject
from ._origin import CALL_DIGEST_FIELDS, identifies_genomi_result


def _pointer(link: JsonObject) -> JsonObject:
    """Foreign calls travel as historical references. A reference never proves local execution."""
    digests = {key: link[key] for key in CALL_DIGEST_FIELDS}
    if not any(digests.values()):
        return link
    return {
        **link,
        **dict.fromkeys(CALL_DIGEST_FIELDS),
        **({"transferred_call": True} if identifies_genomi_result(link) else {}),
        "linked_payload": {**link["linked_payload"], "recorded_on_another_computer": digests},
    }


def localize_links(incoming: list[JsonObject], prior: list[JsonObject]) -> None:
    """Use only a receipt read from this machine, bound to the same entry and measurement.

    A replacement merges the incoming notebook before the old notebook, so a
    returned pointer would otherwise occupy the local receipt's immutable key.
    The two copies may have different later amendments or supersessions.
    """
    immutable = (
        "entry_type", "content", "title", "target", "tags", "created_by", "created_at",
        "decision_status", "agi_snapshot_id", "cited_entry_ids",
    )
    local = {entry["entry_id"]: entry for entry in prior}
    for entry in incoming:
        original = local.get(entry["entry_id"])
        receipts = {}
        if original and all(entry[key] == original[key] for key in immutable):
            receipts = {
                link["link_id"]: link for link in original["evidence_links"] if identifies_genomi_result(link)
            }
        links = []
        for link in entry["evidence_links"]:
            pointer = _pointer(link)
            recorded = receipts.get(link["link_id"])
            if recorded and _pointer(recorded) == pointer:
                links.append(recorded)
            else:
                links.append(pointer)
        entry["evidence_links"] = links
