"""KEGG REST text formats and the gene reads built on them.

KEGG answers in tab-separated link lines and fixed-column flat entries. A
pathway's entry lists its genes with their symbols, and `/list` names many
genes in one request, so neither a pathway's members nor an enzyme's genes
need a request per gene.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable, Iterable

# Gene identifiers named per `/list` request.
_LIST_BATCH_SIZE = 50


def parse_links(text: str) -> list[tuple[str, str]]:
    """The (source, target) pairs of a `/link` or `/list` response."""

    pairs: list[tuple[str, str]] = []
    for line in text.splitlines():
        if "\t" not in line:
            continue
        source, target = line.split("\t", 1)
        pairs.append((" ".join(source.split()), " ".join(target.split())))
    return pairs


def parse_flat_entry(text: str) -> dict[str, list[str]]:
    """A flat entry as its field names, each with the lines filed under it."""

    entry: dict[str, list[str]] = {}
    current_key = ""
    for line in text.splitlines():
        if not line.strip():
            continue
        key = line[:12].strip()
        current_key = key or current_key
        if current_key:
            entry.setdefault(current_key, []).append(line[12:].strip())
    return entry


def pathway_genes(entry: dict[str, list[str]]) -> list[tuple[str, str]]:
    """The (gene identifier, gene symbol) pairs in a human pathway entry's GENE field.

    A GENE line reads ``10327  AKR1A1; aldo-keto reductase family 1 member A1 [KO:K00002]``.
    """

    genes: list[tuple[str, str]] = []
    for line in entry.get("GENE") or []:
        number, _, rest = line.partition(" ")
        if number.isdigit():
            genes.append((f"hsa:{number}", _symbol(rest, number)))
    return genes


def gene_symbols(
    gene_refs: Iterable[str],
    *,
    api_base: str,
    fetch_text: Callable[[str], str],
) -> dict[str, str]:
    """The symbol of each ``hsa:<number>`` gene, read a batch of genes per request."""

    refs = list(dict.fromkeys(gene_refs))
    symbols = {ref: ref.split(":", 1)[-1].upper() for ref in refs}
    for start in range(0, len(refs), _LIST_BATCH_SIZE):
        batch = "+".join(urllib.parse.quote(ref, safe=":") for ref in refs[start : start + _LIST_BATCH_SIZE])
        for ref, description in parse_links(fetch_text(f"{api_base.rstrip('/')}/list/{batch}")):
            if ref in symbols:
                symbols[ref] = _symbol(description, symbols[ref])
    return symbols


def _symbol(description: str, fallback: str) -> str:
    # "AKR1A1, ALDR1, ALR; aldo-keto reductase ..." names the symbol first; a gene
    # without one has only its description.
    names, separator, _ = description.partition(";")
    return names.split(",", 1)[0].strip().upper() if separator and names.strip() else fallback.upper()
