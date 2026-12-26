"""Fetch population and scoped private evidence for one or many alleles in a single snapshot."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...coordinates import chromosome_aliases
from ...runtime.liftover import build_spellings
from ..gnomad_dataset import compatible_frequency_sql
from .clinvar_files import require_output_outside_store
from .clinvar_query import _genotype_support_row
from .connection import (
    _attached_table_exists,
    _ensure_schema,
    _has_attached_shared_evidence,
    connect_evidence,
)
from .constants import SHARED_EVIDENCE_ALIAS
from .helpers import _json_object

Allele = tuple[str, int, str, str]
Record = dict[str, Any]


@dataclass
class AlleleEvidence:
    genome_build: str
    population_source: str | None
    population: str | None
    frequencies: dict[int, list[Record]] = field(default_factory=dict)
    support: dict[int, Record] = field(default_factory=dict)

    def population_query(self, index: int, allele: Allele) -> Record:
        chrom, pos, ref, alt = allele
        rows = self.frequencies.get(index, [])
        return {
            "query": {
                "source": "population_frequency",
                "chrom": chrom, "pos": pos, "ref": ref, "alt": alt,
                "genome_build": self.genome_build,
                "population_source": self.population_source,
                "population": self.population,
            },
            "count": len(rows),
            "records": rows,
        }

    def digest(self) -> str:
        """The ordered allele list is part of the cache entry, including empty probes."""
        h = hashlib.sha256()
        for rows in (self.frequencies, self.support):
            for index, value in rows.items():
                h.update(json.dumps((index, value), sort_keys=True, separators=(",", ":")).encode())
            h.update(b"\n")
        return h.hexdigest()


def read_allele_evidence(
    path: Path,
    alleles: list[Allele],
    *,
    genome_build: str,
    population_source: str | None,
    population: str | None,
    sample_input_id: str | None = None,
    population_limit: int = 500,
    output: Path | None = None,
) -> AlleleEvidence:
    evidence = AlleleEvidence(genome_build, population_source, population)
    if not alleles and output is None:
        return evidence
    with connect_evidence(path, attach_clinvar=False) as conn:
        if output is not None:
            require_output_outside_store(output, conn)
        if not alleles:
            return evidence
        conn.execute("pragma temp_store = memory")
        _ensure_schema(conn)
        if not conn.in_transaction:
            conn.execute("begin")
        stores = ["main"]
        if _has_attached_shared_evidence(conn) and _attached_table_exists(conn, "population_frequencies"):
            stores.append(SHARED_EVIDENCE_ALIAS)
        stores = [db for db in stores if conn.execute(f"select 1 from {db}.population_frequencies limit 1").fetchone()]
        has_support = sample_input_id and conn.execute("select 1 from main.genotype_support limit 1").fetchone()
        if not (stores or has_support):
            return evidence
        # The index belongs to the original candidate, even for synonymous
        # chromosome spellings or two candidates sharing the same position.
        conn.execute("create temp table loci (idx integer, chrom text, pos integer, ref text, alt text)")
        conn.executemany(
            "insert into loci values (?, ?, ?, ?, ?)",
            (
                (index, alias, pos, ref, alt)
                for index, (chrom, pos, ref, alt) in enumerate(alleles)
                for alias in chromosome_aliases(chrom)
            ),
        )
        if stores:
            _population_rows(conn, stores, evidence, population_limit)
        if has_support and sample_input_id:
            _support_rows(conn, sample_input_id, evidence)
    return evidence


def _population_rows(conn: sqlite3.Connection, stores: list[str], evidence: AlleleEvidence, limit: int) -> None:
    builds = {f"build{i}": value for i, value in enumerate(build_spellings(evidence.genome_build))}
    placeholders = ", ".join(f":{key}" for key in builds)
    filters = [f"p.genome_build in ({placeholders})", compatible_frequency_sql(evidence.genome_build)]
    args = {**builds, "source": evidence.population_source, "population": evidence.population, "limit": limit}
    if evidence.population_source is not None:
        filters.append("p.source = :source")
    if evidence.population is not None:
        filters.append("p.population = :population")
    # Keep loci on the outside of the join so a small selection never
    # materializes a union of entire public population panels.
    query = " union all ".join(
        f"""
        select l.idx, {priority} as store, p.rowid as rid, p.chrom, p.pos, p.ref, p.alt,
               p.genome_build, p.source, p.source_version, p.population, p.allele_count,
               p.allele_number, p.allele_frequency, p.homozygote_count, p.source_path, p.imported_at
        from temp.loci l cross join {db}.population_frequencies p
          on p.chrom = l.chrom and p.pos = l.pos and p.ref = l.ref and p.alt = l.alt
        where {' and '.join(filters)}
        """
        for priority, db in enumerate(stores)
    )
    rows = conn.execute(
        f"""
        with matched as ({query}), ranked as (
          select *, row_number() over (
            partition by idx order by source, case when population = 'global' then 0 else 1 end,
            population, store, chrom, rid
          ) as rank from matched
        )
        select idx, chrom, pos, ref, alt, genome_build, source, source_version,
               population, allele_count, allele_number, allele_frequency, homozygote_count,
               source_path, imported_at
        from ranked where rank <= :limit or :limit < 0 order by idx, rank
        """,
        args,
    )
    for row in rows:
        record = dict(row)
        evidence.frequencies.setdefault(record.pop("idx"), []).append(record)


def _support_rows(conn: sqlite3.Connection, sample_input_id: str, evidence: AlleleEvidence) -> None:
    # A database can contain observations for more than one sample or build.
    # Select the latest observation *within* the matching input, never across it.
    rows = conn.execute(
        """
        select l.idx, s.* from temp.loci l cross join main.genotype_support s
          on s.chrom = l.chrom and s.pos = l.pos and s.ref = l.ref and s.alt = l.alt
        where s.genome_build = ?
        order by l.idx, s.created_at desc, s.chrom, s.rowid
        """,
        (evidence.genome_build,),
    )
    for row in rows:
        if row["idx"] in evidence.support:
            continue
        inputs = _json_object(row["raw_json"]).get("sample_input_ids")
        if isinstance(inputs, list) and sample_input_id in inputs:
            evidence.support[row["idx"]] = _genotype_support_row(row)
