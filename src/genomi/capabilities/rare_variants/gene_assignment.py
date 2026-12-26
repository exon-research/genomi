"""Record-scoped gene identities, optional annotations and unphased partners."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from ...evidence.genes import GeneGroup, ReportedGene, ambiguous_symbols, valid_ncbi_gene_id
from ..phenotype import gene_context
from . import gene_constraint
from . import observed_variants as observed

JsonObject = dict[str, Any]
PARTNER_ROW_LIMIT = 20

HOMOZYGOUS = "two_copies_homozygous"
NON_DIPLOID = "non_diploid_call"
POSSIBLE_COMPOUND_HETEROZYGOTE = "possible_compound_heterozygote_phase_unknown"
SINGLE_COPY_DOMINANT = "single_copy_in_dominant_gene"
SINGLE_COPY_X_LINKED = "single_copy_in_x_linked_gene"
SINGLE_COPY_MIXED = "single_copy_in_gene_with_dominant_and_recessive_conditions"
SINGLE_COPY_UNKNOWN = "single_copy_gene_inheritance_not_available"
GENE_ASSIGNMENT_UNRESOLVED = "gene_assignment_unresolved"
CARRIER = "single_copy_carrier_of_recessive_gene"
ZYGOSITY_UNRESOLVED = "zygosity_unresolved"
INHERITANCE_FIT_ORDER = (
    (HOMOZYGOUS, SINGLE_COPY_DOMINANT, SINGLE_COPY_X_LINKED),
    (POSSIBLE_COMPOUND_HETEROZYGOTE,),
    (SINGLE_COPY_MIXED, SINGLE_COPY_UNKNOWN, GENE_ASSIGNMENT_UNRESOLVED, NON_DIPLOID),
    (CARRIER,),
    (ZYGOSITY_UNRESOLVED,),
)


def reported_genes(gene_info: str | None) -> list[ReportedGene]:
    """GENEINFO separates a label from its GeneID at the last colon."""
    genes = set()
    for token in (gene_info or "").split("|"):
        symbol, separator, suffix = token.strip().rpartition(":")
        suffix = suffix.strip()
        if not separator or (suffix not in {"", ".", "-"} and not suffix.removeprefix("-").isdecimal()):
            symbol, suffix = token, ""
        symbol = symbol.strip()
        gene = ReportedGene("" if symbol == "." else symbol, valid_ncbi_gene_id(suffix))
        if gene.symbol or gene.ncbi_gene_id:
            genes.add(gene)
    return sorted(genes, key=lambda gene: (not gene.symbol, gene))


def _assign(row: JsonObject, genes: list[ReportedGene]) -> list[tuple[GeneGroup, JsonObject]]:
    if not genes:
        return []
    row["clinvar"]["reported_genes"] = [gene.evidence() for gene in genes]
    # An extra spelling without an ID contributes no conflicting identifier
    # when the very same label is explicitly identified in this record.
    identified = {gene.normalized_symbol for gene in genes if gene.ncbi_gene_id}
    distinct = [gene for gene in genes if gene.ncbi_gene_id or gene.normalized_symbol not in identified]
    if len({gene.identity for gene in distinct}) == 1:
        if distinct[0].symbol:
            row["gene"] = distinct[0].symbol
        return [(tuple(distinct), row)]

    # ClinVar lists molecular consequences and genes independently.
    row["gene_assignment"] = "unresolved_multiple_clinvar_genes"
    overlaps: JsonObject = {}
    targets = []
    ids: dict[str, set[str]] = defaultdict(set)
    for gene in distinct:
        ids[gene.symbol].add(gene.normalized_id)
    for gene in distinct:
        context = overlaps.setdefault(gene.symbol or f"NCBIGene:{gene.ncbi_gene_id}", {})
        if gene.symbol and len(ids[gene.symbol]) > 1:
            context = context.setdefault("by_ncbi_gene_id", {}).setdefault(gene.normalized_id, {})
        targets.append(((gene,), context))
    row["overlapping_genes"] = overlaps
    return targets


def annotate_genes(
    candidates: list[JsonObject], common: list[JsonObject], gene_info: dict[str, str | None], hpo_ids: list[str]
) -> tuple[list[tuple[str, str, bool]], int]:
    """Resolve all identities before applying any display limits or symptom matches."""
    assigned: dict[str, GeneGroup] = {}
    overlaps: list[tuple[GeneGroup, JsonObject]] = []
    for row in candidates + common:
        genes = reported_genes(gene_info[row["row_id"]])
        targets = _assign(row, genes)
        if len(targets) == 1:
            assigned[row["row_id"]] = targets[0][0]
        else:
            overlaps.extend(targets)

    # GenCC and constraint annotations have other ID namespaces. Only look
    # up the record's own symbol, never another allele's spelling for this ID.
    groups = set(assigned.values()) | {group for group, _ in overlaps}
    reported = {gene for group in groups for gene in group}
    symbols = {gene.normalized_symbol for gene in reported if gene.symbol} - ambiguous_symbols(reported)
    constraint = gene_constraint.constraint_by_gene(symbols)
    inheritance_modes = gene_context.inheritance_modes_by_gene(symbols)
    modes_by_symbol = inheritance_modes or {}
    phenotype = gene_context.phenotype_matches_by_gene(groups, hpo_ids) if hpo_ids else {}

    for group, context in overlaps:
        _add_inheritance_evidence(context, modes_by_symbol.get(group[0].normalized_symbol))
    singles = [(assigned[row["row_id"]], row) for row in candidates if row["row_id"] in assigned]
    for group, target in singles + overlaps:
        symbol = group[0].normalized_symbol
        if constraint and symbol in constraint:
            target["gene_constraint"] = constraint[symbol]
        if phenotype and group in phenotype:
            target["phenotype_match"] = phenotype[group]

    counts: Counter[tuple[str, str]] = Counter()
    partners: dict[tuple[str, str], list[str]] = defaultdict(list)
    for group, row in singles:
        gene = group[0]
        if gene.ncbi_gene_id or gene.normalized_symbol in symbols:
            counts[gene.identity] += 1
            if observed.diploid_heterozygote(row["genotype"]):
                partners[gene.identity].append(row["row_id"])
    for row in candidates:
        group = assigned.get(row["row_id"])
        gene = group[0] if group else None
        row["inheritance_fit"] = _inheritance_fit(
            row, partners.get(gene.identity, []) if gene else [],
            modes_by_symbol.get(gene.normalized_symbol) if gene else None,
        )

    libraries = [
        (gene_constraint.LIBRARY_ID, "gnomad_gene_constraint", constraint is not None),
        ("gencc", "gencc", inheritance_modes is not None),
    ]
    if hpo_ids:
        libraries.append(("hpo", "hpo_gene_annotations", phenotype is not None))
    return libraries, sum(count > 1 for count in counts.values())


def _add_inheritance_evidence(target: JsonObject, modes: list[str] | None) -> None:
    if modes:
        target["gene_inheritance_modes"] = modes
        target["inheritance_source"] = "GenCC"


def _inheritance_fit(row: JsonObject, partners: list[str], modes: list[str] | None) -> JsonObject:
    genotype = row["genotype"]
    dominant = bool(modes) and bool({"autosomal_dominant", "semidominant"}.intersection(modes))
    recessive = bool(modes) and "autosomal_recessive" in modes
    fit: JsonObject = {}
    if genotype["zygosity"] == "unresolved":
        fit["state"] = ZYGOSITY_UNRESOLVED
    elif genotype["ploidy"] != 2:
        fit["state"] = NON_DIPLOID
    elif genotype["zygosity"] == "homozygous":
        fit["state"] = HOMOZYGOUS
    elif "overlapping_genes" in row:
        fit["state"] = GENE_ASSIGNMENT_UNRESOLVED
    elif len(partners) > 1:
        others = [key for key in partners[:PARTNER_ROW_LIMIT + 1] if key != row["row_id"]]
        fit.update({"state": POSSIBLE_COMPOUND_HETEROZYGOTE, "phase": "unknown",
                    "other_rows_in_gene": others[:PARTNER_ROW_LIMIT]})
        if len(partners) - 1 > PARTNER_ROW_LIMIT:
            fit["other_row_count"] = len(partners) - 1
    elif dominant and recessive:
        fit["state"] = SINGLE_COPY_MIXED
    elif dominant:
        fit["state"] = SINGLE_COPY_DOMINANT
    elif recessive:
        fit["state"] = CARRIER
    elif modes and "x_linked" in modes:
        fit["state"] = SINGLE_COPY_X_LINKED
    else:
        fit["state"] = SINGLE_COPY_UNKNOWN
    _add_inheritance_evidence(fit, modes)
    return fit
