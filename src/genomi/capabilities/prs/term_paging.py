"""Stateless continuations for score term audits. A cursor grants no access."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...runtime.context import context_scope
from ...runtime.parameters import prs as policy
from . import accounting

JsonObject = dict[str, Any]


class InvalidTermCursor(ValueError):
    """The page position or the evidence it refers to cannot be verified."""


def validate_cursor(cursor: str | None, offset: int | None) -> None:
    """Reject ambiguous or malformed positions before opening the genome."""
    if cursor is not None and (offset is not None or not re.fullmatch(r"[1-9][0-9]{0,17}-[a-f0-9]{64}", cursor)):
        raise InvalidTermCursor


def _cursor(position: int, evidence: bytes) -> str:
    check = hashlib.sha256(evidence + str(position).encode()).hexdigest()
    return f"{position}-{check}"


@dataclass(frozen=True)
class TermSelection:
    term_status: str
    order_by: str
    skip_ambiguous_palindromic: bool

    def _digest(self, agi_reader: ActiveGenomeIndexReader, context: JsonObject) -> bytes:
        # Use only the approved revision and the evidence actually collected.
        # A cache path, manifest, or summary counts alone cannot identify rows.
        scope = {
            "operation": "prs.check_score_overlap",
            "session": context_scope(),
            "agi_snapshot_id": agi_reader.verified_snapshot_id,
            "agi_artifact_sha256": agi_reader.verified_artifact_sha256,
            "agi_state": agi_reader.parse_state(),
            "reference_pass_failed": bool(agi_reader.readiness.get("reference_pass_failed")),
            "term_status": self.term_status,
            "order_by": self.order_by,
            "skip_ambiguous_palindromic": self.skip_ambiguous_palindromic,
            "thresholds": {p.name: float(p.value()) for p in policy.GROUPS["prs_overlap"]},
            "score_dir": str(Path(context["polygenic_score"]["score_dir"]).resolve()),
            "score_manifest": context["score_manifest"],
            "sample_qc": context["sample_qc"],
        }
        encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256()
        for fragment in encoder.iterencode(scope):
            digest.update(fragment.encode())
        # Stream bounded batches in their original order, before filtering or
        # projecting records. Include pre-lift rows and every dropped term.
        for key in ("score_variants", "matched_variants", "missing_variants", "excluded_variants"):
            rows = context[key]
            digest.update(encoder.encode([key, len(rows)]).encode())
            for start in range(0, len(rows), 128):
                digest.update(encoder.encode(rows[start : start + 128]).encode())
        return digest.digest()

    def page(
        self,
        agi_reader: ActiveGenomeIndexReader,
        context: JsonObject,
        *,
        offset: int | None,
        limit: int,
        cursor: str | None,
    ) -> JsonObject:
        evidence = None
        continuity = "initial" if offset is None else "unbound_offset"
        if cursor is not None:
            offset = int(cursor.partition("-")[0])
            evidence = self._digest(agi_reader, context)
            # Check the position before asking for a potentially deep ranking.
            if cursor != _cursor(offset, evidence):
                raise InvalidTermCursor
            continuity = "verified_cursor"
        page = accounting.term_page(
            context, term_status=self.term_status, order_by=self.order_by, offset=offset or 0, limit=limit
        )
        if cursor is not None and not page["rows"]:
            raise InvalidTermCursor
        page["continuity"] = continuity
        if "next_offset" in page:
            page["next_cursor"] = _cursor(page["next_offset"], evidence or self._digest(agi_reader, context))
        return page
