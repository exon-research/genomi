"""Recognize provider-specific reference evidence without changing raw VCF metrics."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import sqlite3
from typing import Any

from .filtering import is_passing_call
from .record_kinds import RECORD_KIND_REFERENCE_BLOCK
from .vcf import alt_is_reference_only, parse_sample

_SEQUENCING_HEADER = re.compile(r"^##(?:source|dataAnalysisProvider)=Sequencing\.com(?:\s|$)")
SEQUENCING_MIN_DP = "sequencingdotcom_pass_min_dp"


def sequencing_header(line: str) -> bool:
    return bool(_SEQUENCING_HEADER.match(line))


def uses_sequencing_blocks(connection: sqlite3.Connection) -> bool:
    """Read the original declarations once per batch, even for a long or reblocked VCF."""
    row = connection.execute("select value from metadata where key = 'source_format'").fetchone()
    if not row or json.loads(row[0]) not in ("vcf", "gvcf"):
        return False
    return any(
        sequencing_header(line)
        for (line,) in connection.execute(
            "select line from source_header_lines where line glob '##source=*' "
            "or line glob '##dataAnalysisProvider=*'"
        )
    )


@dataclass(frozen=True)
class BlockPolicy:
    primary: bool
    alternate_ranges: tuple[tuple[int, int], ...] = ()

    @property
    def enabled(self):
        return self.primary or bool(self.alternate_ranges)

    def applies(self, offset):
        if offset >= 0:
            return self.primary
        return self.primary != any(lo <= -offset <= hi for lo, hi in self.alternate_ranges)


def block_policy(connection: sqlite3.Connection) -> BlockPolicy:
    # A projected supplemental observation has offset = -agi_supplement.rowid.
    # Only ranges whose policy differs from the primary need to be retained.
    row = connection.execute("select value from metadata where key='agi_alternate_block_ranges'").fetchone()
    ranges = tuple((lo, hi) for lo, hi in json.loads(row[0])) if row else ()
    return BlockPolicy(uses_sequencing_blocks(connection), ranges)


def mark_reference_quality(record: dict[str, Any]) -> None:
    """Sequencing.com snp-indel.genome.vcf uses zero as a block GQ placeholder.

    https://sequencing.com/knowledge-center/faqs/what-types-data-are-provided-your-dna-testing-and-genome-sequencing
    The indexed depth already takes the minimum of DP and MIN_DP. Require
    explicit sample evidence here; neither a site depth nor AD can replace it.
    """
    if record["record_kind"] != RECORD_KIND_REFERENCE_BLOCK or record["genotype_quality"] != 0:
        return
    if _has_block_minimum(record["alt"], record["filter"], record.get("sample") or {}, record.get("depth")):
        record["reference_quality_basis"] = SEQUENCING_MIN_DP


def _has_block_minimum(alt: str | None, site_filter: str, sample: dict[str, str], depth: int | None) -> bool:
    minimum = sample.get("MIN_DP", "")
    return (
        site_filter == "PASS"
        and is_passing_call(site_filter, sample)
        and alt_is_reference_only(alt or "")
        and sample.get("GT") in ("0", "0/0", "0|0")
        and sample.get("GQ") == "0"
        and minimum.isdecimal()
        and 0 < (depth or 0) <= int(minimum)
    )


def block_minimum_count_sql(connection: sqlite3.Connection) -> str:
    """Count raw zeroes with independent quality evidence in the existing QC scan."""
    policy = block_policy(connection)
    if not policy.enabled:
        return "0"

    def has_minimum(alt: str, site_filter: str, fmt: str, sample: str, depth: int | None, offset: int) -> bool:
        return policy.applies(offset) and _has_block_minimum(alt, site_filter, parse_sample(fmt, sample), depth)

    connection.create_function("agi_block_minimum", 6, has_minimum, deterministic=True)
    return f"""sum(case when record_kind = '{RECORD_KIND_REFERENCE_BLOCK}' and genotype_quality = 0
        then agi_block_minimum(alt, filter, format, sample, depth, offset) else 0 end)"""
