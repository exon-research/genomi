"""Read one gnomAD API response, independently of other frequency panels."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from ..gnomad_dataset import VALID_FREQUENCY_SQL
from .allele_evidence import Allele, AlleleEvidence
from .helpers import _gnomad_metadata_key, _gnomad_source_labels

# Exclude VCF imports even if their source labels coincide with API labels.
_RESPONSE_ROWS = """
    chrom = ? and pos = ? and ref = ? and alt = ? and genome_build = ?
    and source_version = ? and source in (?, ?)
    and case when json_valid(raw_info_json)
        then json_extract(raw_info_json, '$.api') = 'gnomad_browser_graphql' end
"""


@dataclass(frozen=True)
class GnomadLookup:
    allele: Allele
    genome_build: str
    dataset: str
    api_url: str

    @property
    def variant_id(self) -> str:
        return "-".join(map(str, self.allele))

    @property
    def key(self) -> str:
        return _gnomad_metadata_key(self.dataset, self.genome_build, self.variant_id)

    @property
    def bindings(self) -> tuple[Any, ...]:
        return (*self.allele, self.genome_build, self.dataset, *_gnomad_source_labels(self.dataset))

    def cached(self, connection: sqlite3.Connection) -> dict[str, Any] | None:
        row = connection.execute("select value from main.metadata where key = ?", (self.key,)).fetchone()
        if row is None:
            return None
        metadata = json.loads(row["value"])
        if not isinstance(metadata, dict) or any(metadata.get(key) != expected for key, expected in (
            ("api_url", self.api_url), ("variant_id", self.variant_id),
            ("genome_build", self.genome_build), ("dataset", self.dataset),
        )):
            return None
        # Older negative entries may represent a missing GraphQL field.
        if metadata.get("found") is not True and not metadata.get("validated_response"):
            return None
        result = self.read(connection)
        if metadata.get("inserted_rows") != result["count"] or metadata.get("found") is not bool(result["count"]):
            return None
        if "records_digest" in metadata and self.digest(result) != metadata["records_digest"]:
            return None
        return result

    @staticmethod
    def digest(result: dict[str, Any]) -> str:
        """Catch partial replacement or edits that preserve the number of records."""
        return hashlib.sha256(json.dumps(result["records"], sort_keys=True).encode()).hexdigest()

    def clear(self, connection: sqlite3.Connection) -> None:
        # Called only after validating a replacement, inside the write transaction.
        connection.execute(f"delete from main.population_frequencies where {_RESPONSE_ROWS}", self.bindings)

    def read(self, connection: sqlite3.Connection) -> dict[str, Any]:
        rows = connection.execute(
            f"""
            select chrom, pos, ref, alt, genome_build, source, source_version,
                   population, allele_count, allele_number, allele_frequency, homozygote_count,
                   source_path, imported_at
            from main.population_frequencies
            where {_RESPONSE_ROWS} and source_path = ? and {VALID_FREQUENCY_SQL}
            order by source, case when population = 'global' then 0 else 1 end, population
            """,
            (*self.bindings, self.api_url),
        )
        evidence = AlleleEvidence(self.genome_build, None, None)
        evidence.frequencies[0] = [dict(row) for row in rows]
        return evidence.population_query(0, self.allele)
