"""Offline local functional, regulatory, constraint, and frequency enrichment for personal SNVs.

Joins a bounded set of candidate SNVs against Genomi's already-installed local
offline libraries (GENCODE GTF, ENCODE cCRE BED, gnomAD v4.1 gene constraint,
and local ``evidence.sqlite`` population frequencies) using mtime/size-validated
in-process caches and single-pass bisect scans. Makes zero network requests and
keeps every evidence layer separate for host-agent synthesis.
"""

from __future__ import annotations

import bisect
from functools import lru_cache
import gzip
from pathlib import Path
from typing import Any

try:
    from isal import igzip as _fast_gzip
except ImportError:  # pragma: no cover
    _fast_gzip = None

from ....active_genome_index.snv_observations import canonical_nuclear_chrom
from ....capabilities.analytical_grounding.analytical_grounding.helpers import (
    _ccre_class,
    _parse_gtf_attributes,
)
from ....capabilities.analytical_grounding.analytical_grounding.library import (
    default_encode_ccre_bed_path,
    default_gencode_gtf_path,
)
from ....capabilities.rare_variants import gene_constraint
from ....evidence.store.connection import connect_evidence
from ....runtime.libraries import manager as library_manager
from . import personal_store

JsonObject = dict[str, Any]

_GENCODE_STRUCTURAL_TYPES = frozenset(
    {"gene", "exon", "CDS", "UTR", "five_prime_utr", "three_prime_utr", "start_codon", "stop_codon"}
)


def _file_cache_key(path: Path) -> tuple[str, int, int]:
    resolved = path.resolve(strict=True)
    st = resolved.stat()
    return (str(resolved), st.st_size, st.st_mtime_ns)


def _open_text_fast(path: Path):
    with path.open("rb") as raw:
        is_gz = raw.read(2) == b"\x1f\x8b"
    if is_gz:
        if _fast_gzip is not None:
            return _fast_gzip.open(path, "rt", encoding="utf-8", errors="replace")
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return path.open("r", encoding="utf-8", errors="replace")


@lru_cache(maxsize=4)
def _cached_gnomad_constraints(path_str: str, _size: int, _mtime_ns: int) -> dict[str, JsonObject]:
    """Parse all MANE Select / canonical gnomAD v4.1 gene constraints once per file revision."""
    chosen: dict[str, tuple[int, JsonObject]] = {}
    with Path(path_str).open("r", encoding="utf-8") as handle:
        header = handle.readline().rstrip("\n").split("\t")
        columns = {name: idx for idx, name in enumerate(header)}
        required = {"gene", "transcript", "mane_select", "canonical", "lof.oe_ci.upper", "lof.pLI", "mis.z_score"}
        if not required.issubset(columns):
            return {}
        i_gene = columns["gene"]
        i_tx = columns["transcript"]
        i_mane = columns["mane_select"]
        i_canon = columns["canonical"]
        i_loeuf = columns["lof.oe_ci.upper"]
        i_pli = columns["lof.pLI"]
        i_mis = columns["mis.z_score"]
        min_len = max(i_gene, i_tx, i_mane, i_canon, i_loeuf, i_pli, i_mis) + 1

        for line in handle:
            fields = line.rstrip("\n").split("\t")
            if len(fields) < min_len or not fields[i_tx].startswith("ENST"):
                continue
            if fields[i_mane] == "true":
                pref = 0
            elif fields[i_canon] == "true":
                pref = 1
            else:
                continue
            symbol = fields[i_gene].strip().upper()
            if not symbol:
                continue
            if symbol in chosen and chosen[symbol][0] <= pref:
                continue
            metrics: JsonObject = {
                "transcript": fields[i_tx],
                "source": gene_constraint.SOURCE,
            }
            pli = _opt_float(fields[i_pli])
            if pli is not None:
                metrics["pli"] = pli
            loeuf = _opt_float(fields[i_loeuf])
            if loeuf is not None:
                metrics["loeuf"] = loeuf
            mis_z = _opt_float(fields[i_mis])
            if mis_z is not None:
                metrics["missense_z"] = mis_z
            chosen[symbol] = (pref, metrics)

    return {symbol: metrics for symbol, (_pref, metrics) in chosen.items()}


def constrained_gene_metrics(max_loeuf: float) -> dict[str, JsonObject] | None:
    """Return ``{GENE_SYMBOL: metrics}`` for all genes with LOEUF <= ``max_loeuf``, or None if library missing."""
    state = library_manager.status(gene_constraint.LIBRARY_ID)
    if not state.get("installed"):
        return None
    tsv_path = Path(str(state["required_paths"][0]))
    if not tsv_path.is_file():
        return None
    all_constraints = _cached_gnomad_constraints(*_file_cache_key(tsv_path))
    return {
        symbol: dict(metrics)
        for symbol, metrics in all_constraints.items()
        if metrics.get("loeuf") is not None and float(metrics["loeuf"]) <= max_loeuf
    }


def cached_constraint_by_gene(genes: set[str]) -> dict[str, JsonObject] | None:
    """Fast cached lookup of gnomAD v4.1 constraint metrics for a set of gene symbols."""
    state = library_manager.status(gene_constraint.LIBRARY_ID)
    if not state.get("installed"):
        return None
    tsv_path = Path(str(state["required_paths"][0]))
    if not tsv_path.is_file():
        return None
    all_constraints = _cached_gnomad_constraints(*_file_cache_key(tsv_path))
    return {
        sym: dict(all_constraints[sym])
        for sym in (g.upper() for g in genes)
        if sym in all_constraints
    }


@lru_cache(maxsize=2)
def _cached_gencode_gene_rows(
    path_str: str, _size: int, _mtime_ns: int
) -> tuple[tuple[int, int, int, str], ...]:
    """Parse all GENCODE nuclear ``gene`` rows once per file revision into a compact tuple."""
    rows: list[tuple[int, int, int, str]] = []
    with _open_text_fast(Path(path_str)) as handle:
        for line in handle:
            if not line or line[0] == "#":
                continue
            head = line.split("\t", 5)
            if len(head) < 6 or head[2] != "gene":
                continue
            canonical = canonical_nuclear_chrom(head[0])
            if canonical is None:
                continue
            try:
                g_start = int(head[3])
                g_end = int(head[4])
            except ValueError:
                continue
            if g_start < 1 or g_end < g_start:
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 9:
                continue
            attrs = _parse_gtf_attributes(parts[8])
            symbol = str(attrs.get("gene_name") or attrs.get("gene") or "").strip().upper()
            if not symbol:
                continue
            rows.append((personal_store.CHROM_TO_CODE[canonical], g_start, g_end, symbol))
    return tuple(rows)


def gencode_intervals_for_gene_set(
    gencode_gtf: Path,
    gene_symbols: set[str],
    *,
    flank_bp: int = 0,
) -> dict[int, list[tuple[int, int, str, int, int]]]:
    """Return sorted ``{chrom_code: [(start, end, symbol, g_start, g_end), ...]}`` using cached gene rows."""
    by_chrom: dict[int, list[tuple[int, int, str, int, int]]] = {}
    if not gene_symbols:
        return by_chrom
    for chrom_code, g_start, g_end, symbol in _cached_gencode_gene_rows(*_file_cache_key(gencode_gtf)):
        if symbol not in gene_symbols:
            continue
        by_chrom.setdefault(chrom_code, []).append(
            (max(1, g_start - flank_bp), g_end + flank_bp, symbol, g_start, g_end)
        )
    for spans in by_chrom.values():
        spans.sort(key=lambda item: (item[0], item[1]))
    return by_chrom


def build_interval_matcher(
    intervals_by_chrom: dict[int, list[tuple[int, int, str, int, int]]],
):
    """Build a fast O(log N) position-to-gene-interval matcher using sorted prefix max-ends."""
    indexed: dict[int, tuple[list[int], list[int], list[tuple[int, int, str, int, int]]]] = {}
    for chrom_code, spans in intervals_by_chrom.items():
        starts = [s[0] for s in spans]
        max_ends: list[int] = []
        running = 0
        for s in spans:
            if s[1] > running:
                running = s[1]
            max_ends.append(running)
        indexed[chrom_code] = (starts, max_ends, spans)

    def match(chrom_code: int, pos: int) -> list[tuple[str, int, int]]:
        entry = indexed.get(chrom_code)
        if entry is None:
            return []
        starts, max_ends, spans = entry
        idx = bisect.bisect_right(starts, pos) - 1
        hits: list[tuple[str, int, int]] = []
        while idx >= 0 and max_ends[idx] >= pos:
            start, end, symbol, g_start, g_end = spans[idx]
            if start <= pos <= end:
                hits.append((symbol, g_start, g_end))
            idx -= 1
        return hits

    return match


def ccre_overlaps_for_positions(
    encode_bed: Path,
    positions_by_chrom: dict[str, list[int]],
) -> dict[tuple[str, int], list[JsonObject]]:
    """Single-pass bisect scan of ENCODE cCRE BED with fast early-reject before full splitting."""
    sorted_pos = {chrom: sorted(set(vals)) for chrom, vals in positions_by_chrom.items() if vals}
    if not sorted_pos:
        return {}
    bounds = {chrom: (vals[0], vals[-1]) for chrom, vals in sorted_pos.items()}
    hits: dict[tuple[str, int], list[JsonObject]] = {}
    with _open_text_fast(encode_bed) as handle:
        for line in handle:
            if not line or line[0] == "#" or line.startswith(("track ", "browser ")):
                continue
            head = line.split("\t", 3)
            if len(head) < 3:
                continue
            canonical = canonical_nuclear_chrom(head[0])
            if canonical is None:
                continue
            chrom_bounds = bounds.get(canonical)
            if chrom_bounds is None:
                continue
            try:
                start = int(head[1]) + 1
                end = int(head[2])
            except ValueError:
                continue
            if end < chrom_bounds[0] or start > chrom_bounds[1]:
                continue
            targets = sorted_pos[canonical]
            idx = bisect.bisect_left(targets, start)
            if idx >= len(targets) or targets[idx] > end:
                continue
            parts = line.rstrip("\n").split("\t")
            feature_id = parts[3].strip() if len(parts) > 3 and parts[3].strip() else f"{canonical}:{start}-{end}"
            ccre_class = _ccre_class(parts)
            while idx < len(targets) and targets[idx] <= end:
                pos = targets[idx]
                hits.setdefault((canonical, pos), []).append(
                    {
                        "feature_id": feature_id,
                        "ccre_class": ccre_class,
                        "start": start,
                        "end": end,
                        "source": "ENCODE cCRE",
                    }
                )
                idx += 1
    return hits


def gencode_overlaps_for_positions(
    gencode_gtf: Path,
    positions_by_chrom: dict[str, list[int]],
) -> dict[tuple[str, int], list[JsonObject]]:
    """Single-pass bisect scan of GENCODE GTF classifying overlapping genes & structural features."""
    sorted_pos = {chrom: sorted(set(vals)) for chrom, vals in positions_by_chrom.items() if vals}
    if not sorted_pos:
        return {}
    bounds = {chrom: (vals[0], vals[-1]) for chrom, vals in sorted_pos.items()}
    raw: dict[tuple[str, int], dict[str, dict[str, Any]]] = {}
    with _open_text_fast(gencode_gtf) as handle:
        for line in handle:
            if not line or line[0] == "#":
                continue
            head = line.split("\t", 5)
            if len(head) < 6 or head[2] not in _GENCODE_STRUCTURAL_TYPES:
                continue
            canonical = canonical_nuclear_chrom(head[0])
            if canonical is None:
                continue
            chrom_bounds = bounds.get(canonical)
            if chrom_bounds is None:
                continue
            try:
                start = int(head[3])
                end = int(head[4])
            except ValueError:
                continue
            if end < chrom_bounds[0] or start > chrom_bounds[1]:
                continue
            targets = sorted_pos[canonical]
            idx = bisect.bisect_left(targets, start)
            if idx >= len(targets) or targets[idx] > end:
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 9:
                continue
            attrs = _parse_gtf_attributes(parts[8])
            symbol = str(attrs.get("gene_name") or attrs.get("gene") or "").strip().upper()
            if not symbol:
                continue
            gene_id = str(attrs.get("gene_id") or "").strip()
            gene_type = str(attrs.get("gene_type") or "").strip()
            ftype = head[2]
            while idx < len(targets) and targets[idx] <= end:
                pos = targets[idx]
                bucket = raw.setdefault((canonical, pos), {})
                entry = bucket.get(symbol)
                if entry is None:
                    entry = {
                        "symbol": symbol,
                        "gene_id": gene_id,
                        "gene_type": gene_type,
                        "feature_types": set(),
                    }
                    bucket[symbol] = entry
                entry["feature_types"].add(ftype)
                idx += 1

    out: dict[tuple[str, int], list[JsonObject]] = {}
    for key, by_gene in raw.items():
        items: list[JsonObject] = []
        for symbol in sorted(by_gene):
            entry = by_gene[symbol]
            ftypes = sorted(entry["feature_types"])
            if "CDS" in entry["feature_types"]:
                region_class = "coding_exon"
            elif entry["feature_types"] & {"UTR", "five_prime_utr", "three_prime_utr"}:
                region_class = "utr"
            elif "exon" in entry["feature_types"]:
                region_class = "non_coding_exon"
            else:
                region_class = "intronic_or_gene_body"
            items.append(
                {
                    "symbol": symbol,
                    **({"gene_id": entry["gene_id"]} if entry["gene_id"] else {}),
                    **({"gene_type": entry["gene_type"]} if entry["gene_type"] else {}),
                    "region_class": region_class,
                    "feature_types": ftypes,
                }
            )
        out[key] = items
    return out


def load_local_population_frequencies(
    evidence_db: Path | None,
    *,
    genome_build: str = "GRCh38",
) -> tuple[dict[tuple[str, int, str, str], list[JsonObject]], str]:
    """Read locally stored population frequencies from ``evidence.sqlite`` (zero network calls)."""
    if evidence_db is None or not evidence_db.is_file():
        return {}, "not_available"
    try:
        with connect_evidence(evidence_db, attach_shared=False) as conn:
            if not conn.execute(
                "select 1 from sqlite_master where type='table' and name='population_frequencies'"
            ).fetchone():
                return {}, "not_available"
            rows = conn.execute(
                """
                select chrom, pos, ref, alt, source, population, allele_frequency, allele_count, allele_number
                from population_frequencies
                where genome_build = ? and allele_frequency is not null
                """,
                (genome_build,),
            ).fetchall()
    except Exception:
        return {}, "unreadable"

    by_allele: dict[tuple[str, int, str, str], list[JsonObject]] = {}
    for row in rows:
        canonical = canonical_nuclear_chrom(str(row["chrom"] or ""))
        if not canonical:
            continue
        key = (canonical, int(row["pos"]), str(row["ref"]).upper(), str(row["alt"]).upper())
        by_allele.setdefault(key, []).append(
            {
                "source": str(row["source"]),
                "population": str(row["population"]),
                "allele_frequency": float(row["allele_frequency"]),
                **({"allele_count": int(row["allele_count"])} if row["allele_count"] is not None else {}),
                **({"allele_number": int(row["allele_number"])} if row["allele_number"] is not None else {}),
            }
        )
    return by_allele, ("attached" if by_allele else "empty")


def enrich_variant_page(
    variants: list[JsonObject],
    *,
    genome_build: str,
    local_pop_freqs: dict[tuple[str, int, str, str], list[JsonObject]],
    local_pop_state: str,
    max_population_frequency: float | None = None,
) -> JsonObject:
    """Attach local GENCODE, ENCODE cCRE, gnomAD gene constraint, and stored frequencies to one page."""
    sources_state: JsonObject = {
        "gencode": "not_installed",
        "encode_ccre": "not_installed",
        "gnomad_gene_constraint": "not_installed",
        "local_population_frequencies": local_pop_state,
    }
    if not variants:
        return sources_state

    positions_by_chrom: dict[str, list[int]] = {}
    for row in variants:
        positions_by_chrom.setdefault(str(row["chrom"]), []).append(int(row["pos"]))

    gencode_gtf = default_gencode_gtf_path(genome_build)
    gencode_hits: dict[tuple[str, int], list[JsonObject]] = {}
    if gencode_gtf is not None and gencode_gtf.is_file():
        gencode_hits = gencode_overlaps_for_positions(gencode_gtf, positions_by_chrom)
        sources_state["gencode"] = "attached"

    encode_bed = default_encode_ccre_bed_path(genome_build)
    ccre_hits: dict[tuple[str, int], list[JsonObject]] = {}
    if encode_bed is not None and encode_bed.is_file():
        ccre_hits = ccre_overlaps_for_positions(encode_bed, positions_by_chrom)
        sources_state["encode_ccre"] = "attached"

    gene_symbols: set[str] = set()
    for row in variants:
        pos_key = (str(row["chrom"]), int(row["pos"]))
        for entry in gencode_hits.get(pos_key, ()):
            gene_symbols.add(str(entry["symbol"]))
        for assoc in row.get("gene_associations") or ():
            if assoc.get("symbol"):
                gene_symbols.add(str(assoc["symbol"]))

    constraints: dict[str, JsonObject] | None = None
    if gene_symbols:
        constraints = cached_constraint_by_gene(gene_symbols)
        if constraints is not None:
            sources_state["gnomad_gene_constraint"] = "attached"
    elif library_manager.status(gene_constraint.LIBRARY_ID).get("installed"):
        sources_state["gnomad_gene_constraint"] = "attached"

    for row in variants:
        chrom = str(row["chrom"])
        pos = int(row["pos"])
        ref = str(row["ref"])
        alt = str(row["alt"])
        pos_key = (chrom, pos)

        if sources_state["gencode"] == "attached":
            overlapping = gencode_hits.get(pos_key, [])
            if overlapping:
                row["overlapping_genes"] = overlapping
            else:
                row["genomic_location_class"] = "intergenic"

        if sources_state["encode_ccre"] == "attached":
            elements = ccre_hits.get(pos_key, [])
            if elements:
                row["regulatory_elements"] = elements

        if constraints:
            row_genes: list[str] = []
            for entry in row.get("overlapping_genes") or ():
                if entry["symbol"] not in row_genes:
                    row_genes.append(entry["symbol"])
            for assoc in row.get("gene_associations") or ():
                sym = assoc.get("symbol")
                if sym and sym not in row_genes:
                    row_genes.append(sym)
            row_constraints = {sym: constraints[sym] for sym in row_genes if sym in constraints}
            if row_constraints:
                row["gene_constraint"] = row_constraints

        freqs = list(local_pop_freqs.get((chrom, pos, ref, alt), ()))
        cv_freqs = (row.get("clinvar") or {}).get("reported_frequencies") or []
        freqs.extend(cv_freqs)
        if freqs:
            max_af = max(float(item["allele_frequency"]) for item in freqs)
            rarity_state = (
                "at_or_above_threshold"
                if max_population_frequency is not None and max_af >= max_population_frequency
                else "rare"
                if max_population_frequency is not None
                else "reported"
            )
            row["population_frequency"] = {
                "state": rarity_state,
                "max_allele_frequency": max_af,
                "records": freqs,
            }
        elif max_population_frequency is not None:
            row["population_frequency"] = {"state": "frequency_not_reported"}

    return sources_state


def _opt_float(value: str) -> float | None:
    try:
        return round(float(value), 4)
    except ValueError:
        return None
