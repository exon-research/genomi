"""Write the complete selected term review at the caller's explicit destination."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from typing import Any, BinaryIO

from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...runtime.parameters import prs as policy
from ...runtime.private_storage import PRIVATE_FILE_MODE, _fsync_directory, refuse_symlink
from . import accounting

JsonObject = dict[str, Any]


class TermExportError(ValueError):
    """The requested new file could not be published."""


@dataclass(frozen=True)
class TermExport:
    destination: Path
    publication: AbstractContextManager[None]

    def write(
        self, agi_reader: ActiveGenomeIndexReader, collected: JsonObject, result: JsonObject,
    ) -> JsonObject:
        """Stage locally, recheck approval at publication and never replace an existing file."""
        target = self.destination
        try:
            refuse_symlink(target.parent)
            with tempfile.TemporaryDirectory(dir=target.parent) as stage:
                pending = Path(stage) / "review"
                with pending.open("xb") as output:
                    os.fchmod(output.fileno(), PRIVATE_FILE_MODE)
                    receipt = _stream(output, agi_reader, collected, result)
                    output.flush()
                    os.fsync(output.fileno())
                with self.publication:
                    os.link(pending, target)
                    _fsync_directory(target.parent)
        except FileExistsError as exc:
            raise TermExportError("Choose a new path for the score review.") from exc
        except OSError as exc:
            raise TermExportError("The score review could not be saved in that folder.") from exc
        return receipt


def _stream(
    output: BinaryIO, agi_reader: ActiveGenomeIndexReader, collected: JsonObject, result: JsonObject,
) -> JsonObject:
    """Avoid a second full list of annotated terms or an in-memory JSON document."""
    page = result["score_terms"]
    envelope = result["evidence_envelope"]
    summary = result["polygenic_score"]
    # Score IDs can be reused for a revised set of weights. Identify every
    # imported row even if the saved selection contains only a subset.
    imported = sha256()
    for variant in collected["score_variants"]:
        line = json.dumps(variant, sort_keys=True, separators=(",", ":"), allow_nan=False)
        imported.update(line.encode() + b"\n")
    metadata = {
        "agi_snapshot_id": agi_reader.verified_snapshot_id or agi_reader.readiness.get("agi_snapshot_id"),
        "agi_state": agi_reader.parse_state(),
        "status": result["status"],
        "sample_qc": result["sample_qc"],
        "polygenic_score": {
            **{name: summary[name] for name in ("pgs_id", "genome_build", "variant_count", "harmonized")},
            "imported_rows_sha256": imported.hexdigest(),
        },
        "criteria": {
            p.name: p.value() for group in ("prs_overlap", "prs_harmonization") for p in policy.GROUPS[group]
        },
        "evidence_envelope": {
            **envelope,
            "observations": {**envelope["observations"], "returned_term_count": page["total"]},
        },
        "limitations": result["limitations"],
    }
    selected = {name: page[name] for name in ("term_status", "order_by", "offset", "total", "coverage_state")}
    digest = sha256()
    encode = json.JSONEncoder(allow_nan=False, separators=(",", ":")).encode

    def emit(text: str) -> None:
        data = text.encode("utf-8")
        output.write(data)
        digest.update(data)

    def begin_object(fields: JsonObject) -> None:
        emit("{")
        for key, value in fields.items():
            emit(encode(key) + ":" + encode(value) + ",")

    begin_object(metadata)
    emit('"score_terms":')
    begin_object(selected)
    emit('"rows":[')
    count = 0
    for row in accounting.term_rows(collected, term_status=page["term_status"], order_by=page["order_by"]):
        if count:
            emit(",")
        emit(encode(row))
        count += 1
    if count != page["total"]:
        raise TermExportError("The selected score terms could not be completely accounted for.")
    emit("]}}\n")
    return {"sha256": digest.hexdigest(), "size_bytes": output.tell(), "row_count": count}
