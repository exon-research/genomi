"""What carried journal records must be before a journal takes them in."""

from __future__ import annotations

import re
from datetime import datetime

from ._clinical_wording import check_entry_wording
from ._clinician_question import check_clinician_question
from ._constants import (
    AMENDMENT_TYPES,
    DECISION_STATUSES,
    ENTRY_TYPES,
    JournalError,
    JsonObject,
)
from ._links import LINK_WORDED_FIELDS, OPERATION_NAME, SOURCE_URL
from ._origin import CALL_DIGEST_FIELDS, identifies_genomi_result, is_genomi_operation
from ._values import text_values, written_text

_RECORD_ID = re.compile(r"(entry|link|amendment)_[0-9a-f]{32}")
_SNAPSHOT_ID = re.compile(r"agi-snapshot-sha256-[a-f0-9]{64}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
LINK_TEXT_FIELDS = ("evidence_id", "finding_id", "coverage_state", "input_digest", "output_digest", "source_url")


def validate_records(records: object) -> None:
    def check(condition: object) -> None:
        if not condition:
            raise JournalError("invalid_transfer_journal", "The carried journal does not match the journal record contract.")

    def text(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip())

    def optional_text(value: object) -> bool:
        return value is None or isinstance(value, str)

    def record_id(value: object, kind: str) -> bool:
        return isinstance(value, str) and bool(_RECORD_ID.fullmatch(value)) and value.startswith(kind + "_")

    def snapshot_id(value: object) -> bool:
        return isinstance(value, str) and bool(_SNAPSHOT_ID.fullmatch(value))

    def timestamp(value: object) -> bool:
        try:
            return isinstance(value, str) and datetime.fromisoformat(value.replace("Z", "+00:00")) is not None
        except ValueError:
            return False

    def acyclic(follows: dict[str, list[str]]) -> bool:
        """No record leads back to itself through the records it points at."""
        settled: set[str] = set()
        for start in follows:
            if start in settled:
                continue
            pending = [(start, iter(follows[start]))]
            on_path = {start}
            while pending:
                node, rest = pending[-1]
                step = next(rest, None)
                if step is None:
                    pending.pop()
                    on_path.discard(node)
                    settled.add(node)
                elif step in on_path:
                    return False
                elif step not in settled:
                    on_path.add(step)
                    pending.append((step, iter(follows[step])))
        return True

    check(isinstance(records, dict) and set(records) == {"agi_snapshot_id", "entries", "copied_snapshots"})
    check(snapshot_id(records["agi_snapshot_id"]))
    entries, copies = records["entries"], records["copied_snapshots"]
    check(isinstance(entries, list) and entries and isinstance(copies, list))
    check(all(isinstance(entry, dict) and record_id(entry.get("entry_id"), "entry") for entry in entries))
    entry_ids = [entry["entry_id"] for entry in entries]
    check(len(entry_ids) == len(set(entry_ids)))
    for entry in entries:
        check(set(entry) == {
            "entry_id", "entry_type", "title", "content", "decision_status", "target", "tags", "created_by",
            "created_at", "updated_at", "agi_snapshot_id", "superseded_by", "parallel_revision_of", "deduplication_key",
            "evidence_links", "amendments", "cited_entry_ids",
        })
        check(entry["superseded_by"] is None or entry["superseded_by"] in entry_ids)
        check(entry["parallel_revision_of"] is None or (
            entry["parallel_revision_of"] in entry_ids and entry["parallel_revision_of"] != entry["entry_id"]
        ))
        key = entry["deduplication_key"]
        check(key is None or (
            isinstance(key, dict) and set(key) == {"deduplication_key", "request_sha256"}
            and text(key["deduplication_key"]) and isinstance(key["request_sha256"], str)
            and bool(_SHA256.fullmatch(key["request_sha256"]))
        ))
        check(entry["entry_type"] in ENTRY_TYPES and text(entry["content"]) and optional_text(entry["title"]))
        check(entry["decision_status"] is None or entry["decision_status"] in DECISION_STATUSES)
        check(isinstance(entry["target"], dict) and isinstance(entry["tags"], list) and all(text(tag) for tag in entry["tags"]))
        check(text(entry["created_by"]) and timestamp(entry["created_at"]) and timestamp(entry["updated_at"]))
        check(snapshot_id(entry["agi_snapshot_id"]))
        check(isinstance(entry["evidence_links"], list) and isinstance(entry["amendments"], list))
        for link in entry["evidence_links"]:
            check(isinstance(link, dict))
            fields = {"link_id", "operation", *LINK_TEXT_FIELDS, "linked_payload", "created_at"}
            if "agi_snapshot_id" in link:
                check(link.get("private_evidence") is True and snapshot_id(link["agi_snapshot_id"]))
                fields.add("agi_snapshot_id")
            flags = set(link) - fields
            check(fields <= set(link) and flags <= {"private_evidence", "transferred_call"})
            check(all(link[flag] is True for flag in flags))
            check(record_id(link["link_id"], "link") and timestamp(link["created_at"]))
            check(isinstance(link["operation"], str) and bool(OPERATION_NAME.fullmatch(link["operation"])))
            check(link["source_url"] is None or bool(SOURCE_URL.fullmatch(link["source_url"])))
            check(all(link[field] is None or bool(_SHA256.fullmatch(link[field])) for field in CALL_DIGEST_FIELDS))
            check(all(optional_text(link[field]) for field in LINK_TEXT_FIELDS) and isinstance(link["linked_payload"], dict))
            if link.get("transferred_call"):
                receipt = link["linked_payload"].get("recorded_on_another_computer")
                check(is_genomi_operation(link["operation"]) and all(link[key] is None for key in CALL_DIGEST_FIELDS))
                check(isinstance(receipt, dict) and set(receipt) == set(CALL_DIGEST_FIELDS))
                check(all(isinstance(value, str) and _SHA256.fullmatch(value) for value in receipt.values()))
        for amendment in entry["amendments"]:
            check(isinstance(amendment, dict)
                  and set(amendment) == {"amendment_id", "amendment_type", "content", "rationale", "created_at"})
            check(record_id(amendment["amendment_id"], "amendment") and amendment["amendment_type"] in AMENDMENT_TYPES)
            check(text(amendment["content"]) and optional_text(amendment["rationale"]) and timestamp(amendment["created_at"]))
        cited = entry["cited_entry_ids"]
        check(isinstance(cited, list) and all(isinstance(item, str) for item in cited))
        check(len(cited) == len(set(cited)) and set(cited) <= set(entry_ids))
    # An entry is replaced once, by a different entry of its own kind, and no chain of versions or citations loops.
    kinds = {entry["entry_id"]: entry["entry_type"] for entry in entries}
    successors = [entry["superseded_by"] for entry in entries if entry["superseded_by"]]
    check(len(successors) == len(set(successors)))
    check(all(kinds[entry["superseded_by"]] == entry["entry_type"] for entry in entries if entry["superseded_by"]))
    check(acyclic({entry["entry_id"]: [entry["superseded_by"]] if entry["superseded_by"] else [] for entry in entries}))
    check(acyclic({entry["entry_id"]: entry["cited_entry_ids"] for entry in entries}))
    _hold_to_the_write_contract(entries)
    for copy in copies:
        check(isinstance(copy, dict))
        keys = {"agi_snapshot_id", "copied_from_agi_snapshot_id"}
        check(set(copy) == keys or (set(copy) == keys | {"measurements_changed"} and copy["measurements_changed"] is True))
        check(snapshot_id(copy["agi_snapshot_id"]) and snapshot_id(copy["copied_from_agi_snapshot_id"]))
        check(copy["agi_snapshot_id"] != copy["copied_from_agi_snapshot_id"])
    check(len({copy["agi_snapshot_id"] for copy in copies}) == len(copies))
    check(acyclic({
        **{copy["copied_from_agi_snapshot_id"]: [] for copy in copies},
        **{copy["agi_snapshot_id"]: [copy["copied_from_agi_snapshot_id"]] for copy in copies},
    }))


def _hold_to_the_write_contract(entries: list[JsonObject]) -> None:
    """Carried entries meet what `journal.append_entry` asks of a new one's wording.

    What a carried claim rests on cannot be checked here: the calls behind it were completed on
    another computer. Its links are kept as pointers, and the journal lists it for review.
    """
    by_id = {entry["entry_id"]: entry for entry in entries}
    citing: dict[str, list[str]] = {}
    for entry in entries:
        for cited in entry["cited_entry_ids"]:
            citing.setdefault(cited, []).append(entry["entry_id"])
    # An entry that named a Genomi call where it was written was read there as resting on that call.
    rests = {
        entry["entry_id"] for entry in entries
        if any(identifies_genomi_result(link) or link.get("transferred_call") for link in entry["evidence_links"])
    }
    reached = list(rests)
    while reached:
        for entry_id in citing.get(reached.pop(), []):
            if entry_id not in rests:
                rests.add(entry_id)
                reached.append(entry_id)
    for entry in entries:
        entry_id, entry_type = entry["entry_id"], entry["entry_type"]
        try:
            question = entry_type == "clinician_question"
            if question:
                check_clinician_question(entry["content"], [
                    name for cited in entry["cited_entry_ids"]
                    for name in (*text_values(by_id[cited]["target"]), *text_values(by_id[cited]["tags"]))
                ])
            key = entry["deduplication_key"]
            check_entry_wording(
                "observation" if question else entry_type,
                [
                    entry["title"], *([] if question else [entry["content"]]),
                    *written_text([entry["tags"], entry["target"], entry["created_by"], key and key["deduplication_key"]]),
                    *(
                        text for link in entry["evidence_links"]
                        for text in written_text([link[field] for field in LINK_WORDED_FIELDS])
                    ),
                    *(amendment[field] for amendment in entry["amendments"] for field in ("content", "rationale")),
                ],
                rests_on_genomi_evidence=entry_id in rests,
            )
        except JournalError as exc:
            raise JournalError(
                "transfer_journal_entry_refused", "A carried journal entry does not meet the journal's write contract.",
                details={"entry_id": entry_id, "refusal": exc.code, **exc.details},
            ) from exc
