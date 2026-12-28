"""Whole-call selection for matched SNVs with repeated observations.

Most alleles have exactly one observation and stay on the scalar SQL path.
For repeats keep all source calls together, including failed or incomplete
calls, so a later threshold change can select a different intact row.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ....active_genome_index.filtering import call_sort_key
from ....active_genome_index.snv_observations import ObservedSnvAllele
from ....runtime.parameters.observations import DEPTH, GQ
from .personal_store import decode_flags

Call = dict[str, Any]


def _call(row: ObservedSnvAllele) -> Call:
    return {
        "genotype": row.genotype,
        "filter": row.filter,
        "genotype_filter": row.genotype_filter,
        "depth": row.depth,
        "genotype_quality": row.genotype_quality,
        "is_pass": row.is_pass,
    }


def _rank(call: Call) -> tuple:
    record = {**call, "sample": {"FT": call["genotype_filter"]}}
    return call_sort_key(
        record, min_depth=DEPTH.default, min_genotype_quality=GQ.default
    ) + (
        call["filter"] or "",
        call["genotype_filter"] or "",
    )


def repeated_calls(obs: ObservedSnvAllele) -> tuple[Call, str]:
    """Choose one actual observation for unfiltered lookups and retain the alternatives."""
    rows = [_call(obs), *map(_call, obs.additional or ())]
    rows.sort(key=_rank)
    return rows[0], json.dumps(rows, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class CallSelection:
    pass_only: bool
    include_unreported: bool
    min_depth: int
    min_gq: int

    def _accept(self, value: int | None, floor: int) -> bool:
        return self.include_unreported if value is None else value >= floor

    def choose(self, raw: str) -> Call | None:
        return next(
            (
                call
                for call in json.loads(raw)
                if (not self.pass_only or call["is_pass"])
                and self._accept(call["depth"], self.min_depth)
                and self._accept(call["genotype_quality"], self.min_gq)
            ),
            None,
        )

    def matches(self, raw: str) -> bool:
        return self.choose(raw) is not None

    def missing_quality(self, raw: str) -> bool:
        return not self.matches(raw) and any(
            (not self.pass_only or call["is_pass"])
            and (call["depth"] is None or call["genotype_quality"] is None)
            for call in json.loads(raw)
        )

    def selected(self, row: Any) -> Any:
        if row["repeated_calls"] is None:
            return {**dict(row), "is_pass": decode_flags(row["flags"])[0]}
        call = self.choose(row["repeated_calls"])
        if call is None:
            raise ValueError("No observation satisfies the query.")
        return {**dict(row), **call}

    def predicate(self, params: list[Any]) -> str:
        clauses = ["(flags & 1) = 1"] if self.pass_only else []
        for col, floor in (
            ("depth", self.min_depth),
            ("genotype_quality", self.min_gq),
        ):
            clauses.append(
                f"({col} is null or {col} >= ?)"
                if self.include_unreported
                else f"{col} >= ?"
            )
            params.append(floor)
        return (
            "(case when repeated_calls is null then "
            + " and ".join(clauses)
            + " else matches_call(repeated_calls) end)"
        )
