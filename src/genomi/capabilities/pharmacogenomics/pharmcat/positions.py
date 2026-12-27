"""Count missing loci reported by PharmCAT, independently of display limits."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ....coordinates import chromosome_key
from ._common import JsonObject

Site = tuple[str, int]


def _site(chrom: object, pos: object) -> Site | None:
    if not isinstance(chrom, str) or not chrom.strip() or chrom.strip() == ".":
        return None
    if isinstance(pos, str) and pos.isascii() and pos.isdigit() and len(pos) <= 12:
        pos = int(pos)
    if type(pos) is not int or pos < 1:
        return None
    return chromosome_key(chrom.strip()), pos


@dataclass
class MissingSites:
    """Keep each input's coordinates until explicit overrides have been applied."""

    vcf: set[Site] = field(default_factory=set)
    matcher: set[Site] = field(default_factory=set)

    def add_vcf(self, fields: list[str]) -> bool:
        site = _site(fields[0], fields[1]) if len(fields) >= 5 else None
        if site is None:
            return False
        self.vcf.add(site)
        return True

    def add_gene(self, result: JsonObject) -> JsonObject:
        data = result.get("matchData")
        if not isinstance(data, dict):
            return {}
        rows = data.get("missingPositions")
        if not isinstance(rows, list):
            return {}
        sites = set()
        for row in rows:
            if not isinstance(row, dict):
                return {}
            site = _site(row.get("chromosome", result.get("chromosome")), row.get("position"))
            if site is None:
                return {}
            sites.add(site)
        self.matcher.update(sites)
        summary: dict[str, Any] = {"missing_position_count": len(sites)}
        for source, label in (
            ("missingRequiredPositions", "missing_required_position_count"),
            ("missingAmp1Positions", "missing_amp_tier_one_position_count"),
        ):
            subset = data.get(source)
            if isinstance(subset, list) and all(isinstance(x, str) for x in subset):
                summary[label] = len(set(subset))
        return summary

    def reconcile(self, result: JsonObject) -> None:
        result.pop("missing_position_overlap_count", None)
        match = result.get("named_allele_match_json", {})
        vcf = result.get("missing_pgx_positions", {})
        if match.get("missing_position_count") is not None and vcf.get("position_count") is not None:
            result["missing_position_overlap_count"] = len(self.matcher & self.vcf)


def reported_missing(artifacts: JsonObject) -> tuple[int | None, list[str]]:
    """Count unique reported loci. Absence of evidence cannot establish zero."""
    sources: dict[str, int] = {}
    incomplete = False
    for name, key in (
        ("named_allele_match_json", "missing_position_count"),
        ("missing_pgx_positions", "position_count"),
    ):
        data = artifacts.get(name) or {}
        if data.get(key) is not None:
            sources[name] = data[key]
        elif data.get("available") or data.get("error") or data.get("path_hidden") or data.get("path"):
            incomplete = True
    n = sum(sources.values()) - artifacts.get("missing_position_overlap_count", 0)
    if not n:
        flagged = any(
            str(row.get("Missing positions")).strip().lower() in {"yes", "true", "1"}
            for row in (artifacts.get("calls_only") or {}).get("rows", [])
        )
        if not sources or incomplete or flagged:
            return None, list(sources)
    return n, list(sources)
