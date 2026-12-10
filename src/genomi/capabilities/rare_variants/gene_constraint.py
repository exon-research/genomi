"""Per-gene constraint metrics from the installed gnomAD constraint library."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ...runtime.libraries import manager as library_manager

JsonObject = dict[str, Any]

LIBRARY_ID = "gnomad-gene-constraint"
SOURCE = "gnomAD v4.1 constraint"


def constraint_by_gene(genes: Iterable[str]) -> dict[str, JsonObject] | None:
    """Return pLI, LOEUF and missense Z for each gene, or ``None`` when the library is not installed.

    A gene's metrics are those of its MANE Select Ensembl transcript, falling
    back to its canonical Ensembl transcript.
    """

    state = library_manager.ensure(LIBRARY_ID)
    if state.get("status") != "available":
        return None
    wanted = {gene.upper() for gene in genes}
    chosen: dict[str, tuple[int, JsonObject]] = {}
    with Path(str(state["required_paths"][0])).open("r", encoding="utf-8") as handle:
        columns = {name: index for index, name in enumerate(handle.readline().rstrip("\n").split("\t"))}
        for line in handle:
            gene = line[: line.find("\t")].upper()
            if gene not in wanted:
                continue
            fields = line.rstrip("\n").split("\t")
            if not fields[columns["transcript"]].startswith("ENST"):
                continue
            if fields[columns["mane_select"]] == "true":
                preference = 0
            elif fields[columns["canonical"]] == "true":
                preference = 1
            else:
                continue
            if gene in chosen and chosen[gene][0] <= preference:
                continue
            metrics = {
                "pli": _number(fields[columns["lof.pLI"]]),
                "loeuf": _number(fields[columns["lof.oe_ci.upper"]]),
                "missense_z": _number(fields[columns["mis.z_score"]]),
            }
            chosen[gene] = (
                preference,
                {
                    **{name: value for name, value in metrics.items() if value is not None},
                    "transcript": fields[columns["transcript"]],
                    "source": SOURCE,
                },
            )
    return {gene: metrics for gene, (_preference, metrics) in chosen.items()}


def _number(value: str) -> float | None:
    try:
        return round(float(value), 4)
    except ValueError:
        return None
