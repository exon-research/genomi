"""A gene label and optional NCBI GeneID as reported together by one source."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import NamedTuple


def valid_ncbi_gene_id(value: str) -> str:
    """Keep the reported digits of a positive decimal GeneID."""
    digits = value.strip()
    return digits if digits.isascii() and digits.isdecimal() and digits.lstrip("0") else ""


class ReportedGene(NamedTuple):
    symbol: str
    ncbi_gene_id: str = ""

    @property
    def normalized_symbol(self) -> str:
        return self.symbol.upper()

    @property
    def normalized_id(self) -> str:
        return self.ncbi_gene_id.lstrip("0")

    @property
    def identity(self) -> tuple[str, str]:
        # The two namespaces never join, even for a numeric symbol.
        if self.ncbi_gene_id:
            return "ncbi_gene_id", self.normalized_id
        return "symbol", self.normalized_symbol

    def evidence(self) -> dict[str, str]:
        return {key: value for key, value in self._asdict().items() if value}


# One or more labels for one identity on a single source record.
GeneGroup = tuple[ReportedGene, ...]


def ambiguous_symbols(genes: Iterable[ReportedGene]) -> set[str]:
    ids_by_symbol: dict[str, set[str]] = defaultdict(set)
    for gene in genes:
        if gene.symbol and gene.ncbi_gene_id:
            ids_by_symbol[gene.normalized_symbol].add(gene.normalized_id)
    return {symbol for symbol, ids in ids_by_symbol.items() if len(ids) > 1}
