"""Per-gene context for a set of genes, read from the installed GenCC and HPO libraries.

Each function returns ``None`` when its library is not installed, so a caller
can tell "no record for this gene" apart from "the library was not consulted".
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ...evidence.genes import GeneGroup, ReportedGene, ambiguous_symbols, valid_ncbi_gene_id
from .phenotype._base import HPO_ID_RE, PRIMARY_GENE_DISEASE_CLASSIFICATIONS, _normalize_genes, _normalize_hpo_ids
from .phenotype.annotations import (
    _iter_gencc_rows,
    _iter_hpo_gene_rows,
    _resolve_gencc_file,
    _resolve_hpo_gene_file,
)

INHERITANCE_MODES = (
    "autosomal_dominant",
    "autosomal_recessive",
    "x_linked",
    "semidominant",
    "mitochondrial",
)


def inheritance_modes_by_gene(genes: Iterable[str]) -> dict[str, list[str]] | None:
    """Inheritance modes GenCC records for each gene at Definitive or Strong validity."""

    gencc_file = _resolve_gencc_file(gencc_file=None)
    if gencc_file is None:
        return None
    wanted = set(_normalize_genes(genes))
    modes: dict[str, set[str]] = {}
    for row in _iter_gencc_rows(gencc_file):
        gene = row.get("gene_symbol", "").upper()
        if gene not in wanted or row.get("classification_title") not in PRIMARY_GENE_DISEASE_CLASSIFICATIONS:
            continue
        mode = _inheritance_mode(row.get("moi_title", ""))
        if mode:
            modes.setdefault(gene, set()).add(mode)
    return {gene: [mode for mode in INHERITANCE_MODES if mode in found] for gene, found in modes.items()}


def phenotype_matches_by_gene(
    groups: set[GeneGroup], hpo_ids: Iterable[str]
) -> dict[GeneGroup, dict[str, Any]] | None:
    """Join by declared NCBI GeneID, or an unambiguous name when one side lacks it."""
    path = _resolve_hpo_gene_file(hpo_gene_file=None)
    if path is None:
        return None
    wanted = {gene for group in groups for gene in group}
    wanted_terms = _normalize_hpo_ids(hpo_ids)
    by_symbol: dict[str, set[ReportedGene]] = {gene.normalized_symbol: set() for gene in wanted if gene.symbol}
    by_id: dict[str, set[ReportedGene]] = {gene.normalized_id: set() for gene in wanted if gene.ncbi_gene_id}
    terms: dict[ReportedGene, set[str]] = {}
    for row in _iter_hpo_gene_rows(path):
        symbol = row["gene"].strip()
        identifier = valid_ncbi_gene_id(row.get("ncbi_gene_id", ""))
        gene = ReportedGene("" if symbol == "." else symbol, identifier)
        if gene.normalized_symbol not in by_symbol and gene.normalized_id not in by_id:
            continue
        term = row["hpo_id"].strip().upper()
        if not HPO_ID_RE.fullmatch(term):
            continue
        if gene.normalized_symbol in by_symbol:
            by_symbol[gene.normalized_symbol].add(gene)
        if gene.normalized_id in by_id:
            by_id[gene.normalized_id].add(gene)
        seen = terms.setdefault(gene, set())
        if term in wanted_terms:
            seen.add(term)

    ambiguous = ambiguous_symbols(wanted.union(terms))
    result = {}
    for group in groups:
        # Include only the names declared together on this specific record.
        # A new label on another allele with the same ID cannot supply a symbol match.
        identifier = group[0].normalized_id
        related = set(by_id.get(identifier, ()))
        for gene in group:
            related.update(by_symbol.get(gene.normalized_symbol, ()))
        context = _hpo_evidence(identifier, related, terms, wanted_terms, ambiguous)
        if context:
            result[group] = context
    return result


def _hpo_evidence(
    identifier: str,
    related: set[ReportedGene],
    terms: dict[ReportedGene, set[str]],
    wanted_terms: list[str],
    ambiguous: set[str],
) -> dict[str, Any] | None:
    matches, conflicts = [], []
    matched_terms: set[str] = set()
    for source in sorted(related):
        evidence = {**source.evidence(), "hpo_ids": [term for term in wanted_terms if term in terms[source]]}
        if identifier and source.ncbi_gene_id:
            if source.normalized_id != identifier:
                conflicts.append(evidence)
                continue
            basis = "ncbi_gene_id"
        elif source.normalized_symbol not in ambiguous:
            basis = "symbol"
        else:
            continue
        matches.append({**evidence, "matched_by": basis})
        matched_terms.update(terms[source])

    if not matches and not conflicts:
        return None
    context: dict[str, Any] = {"source": "HPO gene annotations", "supplied_count": len(wanted_terms)}
    if matches:
        context.update(
            matched_hpo_ids=[term for term in wanted_terms if term in matched_terms],
            matched_count=len(matched_terms),
            matches=matches,
        )
    if conflicts:
        context["conflicting_annotations"] = conflicts
    return context


def _inheritance_mode(moi_title: str) -> str | None:
    title = moi_title.strip().lower()
    if title.startswith("x-linked"):
        return "x_linked"
    if "semidominant" in title or "semi-dominant" in title:
        return "semidominant"
    if "autosomal recessive" in title:
        return "autosomal_recessive"
    if "autosomal dominant" in title:
        return "autosomal_dominant"
    if "mitochondrial" in title:
        return "mitochondrial"
    return None
