"""Immutable public ClinVar index. Only the installed VCF feeds this writer."""

from __future__ import annotations

import gzip
import json
import sqlite3
import zlib
from collections.abc import Iterable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

from ...active_genome_index.observations import normalize_allele
from ...active_genome_index.vcf import parse_info
from ...runtime.external import file_metadata, utc_now
from ...runtime.liftover import build_spellings
from ...runtime.sqlite_support import connect_readonly_sqlite, connect_sqlite
from ...runtime.static_dependencies import infer_genome_build_from_metadata
from .constants import CLINVAR_GENE_INDEX_RULE_SET_VERSION, CLINVAR_RSID_INDEX_RULE_SET_VERSION
from .helpers import (
    _clinvar_rsids,
    _gene_symbols,
    _header_metadata,
    _none_if_dot,
    _string_value,
    _vcf_header_lines,
)


class IncompleteClinVarRelease(ValueError):
    """The installed library cannot be used as a full public release."""


# Store the full INFO payload once in independently readable blocks. Exact
# matching, gene and rsID queries only touch the indexed projections.
_BLOCK_ROWS = 128
_SCHEMA = """
create table metadata(key text primary key, value text not null) without rowid;
create table alleles(
    id integer primary key, chrom text not null, pos integer not null,
    ref text not null, alt text not null, clinvar_id text, allele_id text,
    description_id integer not null, hgvs text
);
create table descriptions(
    id integer primary key, clinical_significance text, review_status text,
    conditions text, gene_info text
);
create table gene_links(
    gene_symbol text, variant_rowid integer, primary key(gene_symbol, variant_rowid)
) without rowid;
create table rsid_links(
    rsid text, variant_rowid integer, primary key(rsid, variant_rowid)
) without rowid;
create table info_blocks(id integer primary key, payload blob not null);
"""


def _public_records(source: Path) -> Iterator[list[str]]:
    """An installed ClinVar reference contains sites only. Reject partial rows and sample columns."""
    opener = gzip.open if source.suffix == ".gz" else open
    with opener(source, "rt", encoding="utf-8") as handle:
        header = False
        for line in handle:
            if (not header and line.startswith("##")) or not line.strip():
                continue
            fields = line.rstrip("\r\n").split("\t")
            if not header and fields == ["#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO"]:
                header = True
                continue
            if not header or len(fields) != 8:
                raise IncompleteClinVarRelease("Expected a sites-only ClinVar VCF with eight columns")
            if (
                not fields[1].isdecimal() or not 0 < int(fields[1]) < 2**63
                or not fields[0] or not fields[3] or not all(fields[4].split(","))
            ):
                raise IncompleteClinVarRelease("Invalid ClinVar location or alleles")
            yield fields


def _require_build(lines: Iterable[str], build: str) -> None:
    try:
        reference = infer_genome_build_from_metadata(lines)
    except ValueError as exc:
        raise IncompleteClinVarRelease("Conflicting ClinVar reference declarations") from exc
    if reference and reference not in build_spellings(build):
        raise IncompleteClinVarRelease("ClinVar reference does not match the requested build")


def read_clinvar_header(source: Path, build: str) -> dict[str, str]:
    # Validate every declaration before reducing repeated keys to the first value.
    lines = list(_vcf_header_lines(source))
    _require_build(lines, build)
    return _header_metadata(lines)


def require_cached_build(metadata: dict[str, Any], build: str) -> None:
    header = metadata.get("clinvar_source_header", {})
    if not isinstance(header, dict):
        raise IncompleteClinVarRelease("Invalid ClinVar header metadata")
    _require_build((f"##{key}={value}" for key, value in header.items()), build)


def build_index(path: Path, source: Path, build: str, digest: str) -> None:
    header = read_clinvar_header(source, build)
    version = header.get("fileDate") or header.get("source")
    scanned = alleles = genes = rsids = chr_rows = 0
    imported_at = utc_now()
    with connect_sqlite(path) as db:
        db.execute("pragma cache_size = -8192")
        db.execute("pragma temp_store = file")
        db.execute("pragma temp.cache_size = -2048")
        db.executescript(_SCHEMA)
        # Append links in VCF order, then bulk-load the reverse indexes in
        # primary-key order. SQLite can spill both sorts to disk.
        db.execute("create temp table genes(symbol text, allele integer)")
        db.execute("create temp table rsids(rsid text, allele integer)")

        # Nearby alleles frequently share all four strings. Eviction only
        # affects deduplication, never which description an allele references.
        @lru_cache(maxsize=16_384)
        def description(sig, review, conditions, gene_info):
            return db.execute(
                "insert into descriptions values(null, ?, ?, ?, ?)",
                (sig, review, conditions, gene_info),
            ).lastrowid

        block: list[bytes] = []
        rows = []
        gene_links = []
        rsid_links = []

        def flush() -> None:
            db.executemany("insert into alleles values(?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            db.executemany("insert into temp.genes values(?, ?)", gene_links)
            db.executemany("insert into temp.rsids values(?, ?)", rsid_links)
            db.execute(
                "insert into info_blocks values(?, ?)",
                ((alleles - 1) // _BLOCK_ROWS, zlib.compress(b"\n".join(block))),
            )
            rows.clear()
            gene_links.clear()
            rsid_links.clear()
            block.clear()

        for chrom, pos, variant_id, ref, alts, _, _, raw in _public_records(source):
            scanned += 1
            ref = normalize_allele(ref)
            info = parse_info(raw)
            payload = json.dumps(info).encode()
            gene_info = _string_value(info.get("GENEINFO"))
            label = description(
                _string_value(info.get("CLNSIG")), _string_value(info.get("CLNREVSTAT")),
                _string_value(info.get("CLNDN")), gene_info,
            )
            symbols = _gene_symbols(gene_info) if gene_info else ()
            identifiers = _clinvar_rsids(info.get("RS"))
            for alt in alts.split(","):
                alleles += 1
                chr_rows += chrom.lower().startswith("chr")
                rows.append((
                    alleles, chrom, int(pos), ref, normalize_allele(alt), _none_if_dot(variant_id),
                    _string_value(info.get("ALLELEID")), label, _string_value(info.get("CLNHGVS")),
                ))
                gene_links.extend((gene, alleles) for gene in symbols)
                rsid_links.extend((rsid, alleles) for rsid in identifiers)
                genes += len(symbols)
                rsids += len(identifiers)
                block.append(payload)
                if len(block) == _BLOCK_ROWS:
                    flush()
        if block:
            flush()
        if not alleles:
            raise IncompleteClinVarRelease("The installed ClinVar VCF contains no alleles")
        description.cache_clear()
        db.execute("insert into gene_links select * from temp.genes order by symbol, allele")
        db.execute("insert into rsid_links select * from temp.rsids order by rsid, allele")
        db.execute("create index clinvar_variant_idx on alleles(chrom, pos, ref, alt)")
        facts = {
            "clinvar_source": file_metadata(source),
            "clinvar_source_version": version,
            "clinvar_genome_build": build,
        }
        indexed = {**facts, "clinvar_records": alleles}
        metadata = {
            **facts,
            "clinvar_source_sha256": digest,
            "clinvar_normalized_sequences": True,
            "clinvar_source_header": header,
            "clinvar_max_records": None,
            "clinvar_imported_at": imported_at,
            "clinvar_gene_index": {**indexed, "rule_set_version": CLINVAR_GENE_INDEX_RULE_SET_VERSION},
            "clinvar_rsid_index": {**indexed, "rule_set_version": CLINVAR_RSID_INDEX_RULE_SET_VERSION},
            "clinvar_counts": {
                "records": scanned, "alleles": alleles, "gene_links": genes, "rsid_links": rsids,
                "chr_rows": chr_rows,
            },
        }
        db.executemany(
            "insert into metadata values(?, ?)",
            ((key, json.dumps(value, sort_keys=True)) for key, value in metadata.items()),
        )
        db.commit()
        if db.execute("pragma quick_check").fetchone()[0] != "ok":
            raise RuntimeError("ClinVar index integrity check failed")


def index_metadata(db: sqlite3.Connection, schema: str) -> dict[str, Any]:
    return {key: json.loads(value) for key, value in db.execute(f"select key, value from {schema}.metadata")}


def current_gene_index(metadata: dict[str, Any]) -> bool:
    """An older public release remains readable even when its derived links need rebuilding."""
    links = metadata.get("clinvar_gene_index")
    return isinstance(links, dict) and links.get("rule_set_version") == CLINVAR_GENE_INDEX_RULE_SET_VERSION


def current_allele_index(metadata: dict[str, Any]) -> bool:
    """A verified release can still serve reads while its exact keys await materialization."""
    return metadata.get("clinvar_normalized_sequences") is True


def validate_index(metadata: dict[str, Any], build: str, digest: str) -> bool:
    try:
        require_cached_build(metadata, build)
    except IncompleteClinVarRelease:
        return False
    counts = metadata.get("clinvar_counts")
    rsids = metadata.get("clinvar_rsid_index")
    return (
        metadata.get("clinvar_source_sha256") == digest
        and metadata.get("clinvar_genome_build") == build
        and isinstance(counts, dict)
        and all(isinstance(counts.get(k), int) and counts[k] >= 0 for k in (
            "records", "alleles", "gene_links", "rsid_links", "chr_rows",
        ))
        and counts["alleles"] >= counts["records"] > 0
        and isinstance(rsids, dict)
        and rsids.get("rule_set_version") == CLINVAR_RSID_INDEX_RULE_SET_VERSION
    )


def read_index(path: Path, build: str, digest: str) -> dict[str, Any] | None:
    try:
        with connect_readonly_sqlite(path) as db:
            metadata = index_metadata(db, "main")
            if validate_index(metadata, build, digest):
                return metadata
    except (sqlite3.DatabaseError, ValueError):
        return None
    return None


def info_rows(payload: bytes) -> list[bytes]:
    return zlib.decompress(payload).split(b"\n")


def install_index_views(db: sqlite3.Connection, schema: str, metadata: dict[str, Any]) -> None:
    """Expose the canonical projection including row IDs without inflating INFO during ordinary queries."""
    alleles = "a.ref, a.alt"
    if not current_allele_index(metadata):
        db.create_function("clinvar_allele", 1, normalize_allele, deterministic=True)
        alleles = "clinvar_allele(a.ref) as ref, clinvar_allele(a.alt) as alt"
    unpack = lru_cache(maxsize=4)(info_rows)
    db.create_function("clinvar_info", 2, lambda payload, offset: unpack(payload)[offset].decode(), deterministic=True)
    build, path, version, timestamp = db.execute(
        "select quote(?), quote(?), quote(?), quote(?)",
        (metadata["clinvar_genome_build"], metadata["clinvar_source"]["path"],
         metadata["clinvar_source_version"], metadata["clinvar_imported_at"]),
    ).fetchone()
    db.execute(f"""
        create temp view clinvar_variants as
        select a.id as rowid, a.chrom, a.pos, {alleles}, {build} as genome_build,
               a.clinvar_id, a.allele_id, d.clinical_significance, d.review_status,
               d.conditions, d.gene_info, a.hgvs,
               (select clinvar_info(b.payload, (a.id - 1) % {_BLOCK_ROWS})
                from {schema}.info_blocks b where b.id = (a.id - 1) / {_BLOCK_ROWS}) as raw_info_json,
               {path} as source_path, {version} as source_version, {timestamp} as imported_at
        from {schema}.alleles a join {schema}.descriptions d on d.id = a.description_id
    """)
    for name, table in (("genes", "gene_links"), ("rsids", "rsid_links")):
        db.execute(f"""
            create temp view clinvar_variant_{name} as
            select *, {build} as genome_build from {schema}.{table}
        """)
