"""Restrict cached observations to one immutable index or to public evidence."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class SampleEvidenceScope:
    """The verified revision used to write sample rows. An empty scope is public-only."""

    agi_path: Path | None = None
    agi_snapshot_id: str | None = None
    approved_store: bool = False
    # Profile-owned notes persist across revisions. Sample rows must also match the exact revision.
    agi_id: str | None = None

    @property
    def private_store(self) -> bool:
        """Access to a matches file is independent of the research database."""
        return self.approved_store and not self.public_only

    @property
    def research_params(self) -> dict[str, str | None]:
        """Keep the same owner constraint for direct, gene, and ranked research reads."""
        if self.private_store and self.agi_id:
            return {"scope": None, "research_agi_id": self.agi_id}
        return {"scope": "shared"}

    @property
    def public_only(self) -> bool:
        return self.agi_path is None or not self.agi_snapshot_id


def sample_filter(
    scope: SampleEvidenceScope | None, table: Literal["sample_qc", "genotype_support", "region_callability"],
) -> tuple[str, tuple[str, ...]]:
    """Low-level history queries omit the scope. Operations always supply it."""
    if scope is None:
        return "", ()
    if not scope.private_store:
        return " and 0", ()
    # QC and callability use the immutable revision path as their primary key.
    # Genotype support also carries the snapshot ID and original file digest.
    # A shared original digest cannot establish that the snapshot is current.
    clause = " and agi_path = ?"
    values: tuple[str, ...] = (str(scope.agi_path),)
    if table != "sample_qc":
        clause += " and case when json_valid(raw_json) then json_extract(raw_json, '$.agi_path') = agi_path end"
    if table == "genotype_support":
        clause += " and case when json_valid(raw_json) then json_extract(raw_json, '$.sample_input_ids[0]') = ? end"
        values += (scope.agi_snapshot_id,)
    return clause, values
