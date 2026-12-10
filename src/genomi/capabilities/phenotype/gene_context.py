"""Per-gene context for a set of genes, read from the installed GenCC and HPO libraries.

Each function returns ``None`` when its library is not installed, so a caller
can tell "no record for this gene" apart from "the library was not consulted".
"""

from __future__ import annotations

from collections.abc import Iterable

from .phenotype._base import PRIMARY_GENE_DISEASE_CLASSIFICATIONS, _normalize_genes, _normalize_hpo_ids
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


def matched_hpo_ids_by_gene(genes: Iterable[str], hpo_ids: Iterable[str]) -> dict[str, list[str]] | None:
    """Which of the supplied HPO terms the HPO gene annotations list for each gene."""

    hpo_gene_file = _resolve_hpo_gene_file(hpo_gene_file=None)
    if hpo_gene_file is None:
        return None
    wanted_genes = set(_normalize_genes(genes))
    wanted_terms = _normalize_hpo_ids(hpo_ids)
    matched: dict[str, set[str]] = {}
    for row in _iter_hpo_gene_rows(hpo_gene_file):
        gene = row["gene"].upper()
        if gene in wanted_genes and row["hpo_id"] in wanted_terms:
            matched.setdefault(gene, set()).add(row["hpo_id"])
    return {gene: [term for term in wanted_terms if term in found] for gene, found in matched.items()}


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
