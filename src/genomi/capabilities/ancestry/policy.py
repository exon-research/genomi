from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ...runtime.parameters import ancestry as thresholds

JsonObject = dict[str, Any]


@dataclass(frozen=True)
class AncestryPanelPolicy:
    genome_build: str
    aliases: tuple[str, ...]
    panel_id: str
    library: str
    title: str
    source: str
    source_panel_id: str | None = None
    source_genome_build: str | None = None
    build_method: str | None = None


PANELS: tuple[AncestryPanelPolicy, ...] = (
    AncestryPanelPolicy(
        genome_build="GRCh38",
        aliases=("grch38", "hg38", "38", "b38"),
        panel_id="1000g_30x_grch38",
        library="ancestry-1000g-30x-grch38",
        title="1000 Genomes 30x GRCh38 ancestry PCA panel",
        source="IGSR / 1000 Genomes Project 30x GRCh38 collection",
    ),
    AncestryPanelPolicy(
        genome_build="GRCh37",
        aliases=("grch37", "hg19", "37", "b37"),
        panel_id="1000g_30x_grch37",
        library="ancestry-1000g-30x-grch37",
        title="1000 Genomes 30x ancestry PCA panel lifted to GRCh37",
        source="IGSR / 1000 Genomes Project 30x GRCh38 collection, lifted locally to GRCh37",
        source_panel_id="1000g_30x_grch38",
        source_genome_build="GRCh38",
        build_method="produced locally by lifting the GRCh38 panel via UCSC chain files",
    ),
)
SUPPORTED_BUILDS: tuple[str, ...] = tuple(panel.genome_build for panel in PANELS)
PANEL_LIBRARIES: tuple[str, ...] = tuple(panel.library for panel in PANELS)


def normalize_build(value: str | None, *, default: str = "GRCh38") -> str:
    text = str(value or default).strip()
    normalized = text.lower()
    if not normalized:
        normalized = default.lower()
    for panel in PANELS:
        if normalized == panel.genome_build.lower() or normalized in panel.aliases:
            return panel.genome_build
    return text or default


def panel_for_build(genome_build: str | None) -> AncestryPanelPolicy:
    normalized = normalize_build(genome_build)
    for panel in PANELS:
        if panel.genome_build == normalized:
            return panel
    raise ValueError(f"unsupported genome build for ancestry panel: {genome_build}")


def supported_build_payload() -> list[JsonObject]:
    return [
        {
            "genome_build": panel.genome_build,
            "aliases": list(panel.aliases),
            "panel_id": panel.panel_id,
            "library": panel.library,
            "title": panel.title,
            **(
                {
                    "source_panel_id": panel.source_panel_id,
                    "source_genome_build": panel.source_genome_build,
                    "build_method": panel.build_method,
                }
                if panel.source_panel_id
                else {}
            ),
        }
        for panel in PANELS
    ]


def _overlap_settings() -> JsonObject:
    return {p.name: p.value() for p in thresholds.GROUPS["ancestry_overlap"]}


def overlap_params(agi_id: str, genome_build: str) -> JsonObject:
    """Inputs shared by sample overlap, projection and reference placement."""
    return {"agi_id": agi_id, "genome_build": genome_build, **_overlap_settings()}


def overlap_thresholds() -> JsonObject:
    return {
        "graded_by": "fraction of the original PCA panel covered by usable sample dosages",
        **_overlap_settings(),
        "absolute_marker_floor": None,
    }


def assess_overlap(fraction: float) -> JsonObject:
    """Derive permission, grade and explanation from the same exact fraction."""
    thresholds.validate()
    allowed = fraction >= thresholds.MIN_OVERLAP.value()
    if not allowed:
        quality = "insufficient"
    elif fraction >= thresholds.HIGH_OVERLAP.value():
        quality = "high"
    elif fraction >= thresholds.MODERATE_OVERLAP.value():
        quality = "moderate"
    else:
        quality = "low"
    pct = f"{100 * fraction:g}%"
    if not allowed:
        note = f"Projection covers only {pct} of the original PCA panel. Withhold reference-similarity interpretation."
    else:
        note = f"Projection covers {pct} of the original PCA panel with {quality} marker-overlap quality."
        if quality == "low":
            note += " Use reference-neighbor context only."
    return {
        "overlap_fraction": fraction,
        "overlap_status": "completed" if allowed else "insufficient_overlap",
        "projection_allowed": allowed,
        "marker_overlap_quality": quality,
        "thresholds": overlap_thresholds(),
        "note": note,
    }
