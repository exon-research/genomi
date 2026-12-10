"""A small ancestry PCA panel on disk, in the shape the installed panel has."""

from __future__ import annotations

import csv
import json
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from genomi.capabilities.ancestry import reference_panels


def write_synthetic_panel(
    output_dir: Path,
    *,
    samples: list[dict[str, object]],
    markers: list[dict[str, object]],
    genotype_rows: list[list[float | None]],
    component_count: int,
    genome_build: str = "GRCh38",
    panel_id: str | None = None,
    panel_library: str | None = None,
    panel_title: str | None = None,
) -> None:
    """Write a panel artifact for projection tests.

    Production builds live in the genomi-ancestry-panel repo; this is a
    test-only fixture that produces the same on-disk shape so the projection
    code path under test sees a real artifact.
    """
    matrix = np.asarray(
        [[np.nan if value is None else float(value) for value in row] for row in genotype_rows],
        dtype=float,
    )
    means = np.nanmean(matrix, axis=1)
    scales = np.nanstd(matrix, axis=1, ddof=0)
    scales[~np.isfinite(scales) | (scales <= 0)] = 1.0
    imputed = np.where(np.isnan(matrix), means[:, None], matrix)
    standardized = ((imputed - means[:, None]) / scales[:, None]).T
    k = max(1, min(int(component_count), standardized.shape[0], standardized.shape[1]))
    u, singular, vt = np.linalg.svd(standardized, full_matrices=False)
    scores = u[:, :k] * singular[:k]
    loadings = vt[:k, :].T
    component_names = [f"PC{index + 1}" for index in range(k)]
    output_dir.mkdir(parents=True, exist_ok=True)

    def write_tsv(name: str, fieldnames: list[str], rows: Iterable[dict[str, object]]) -> None:
        with (output_dir / name).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames, delimiter="\t", extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow(row)

    marker_rows = [
        {
            **marker,
            "marker_id": marker.get("marker_id") or f"{marker['chrom']}:{marker['pos']}:{marker['ref']}:{marker['alt']}",
            "mean": f"{float(means[index]):.10g}",
            "scale": f"{float(scales[index]):.10g}",
        }
        for index, marker in enumerate(markers)
    ]
    write_tsv(reference_panels.SAMPLES_NAME, ["sample_id", "population", "superpopulation", "sex"], samples)
    write_tsv(reference_panels.MARKERS_NAME, ["marker_id", "chrom", "pos", "ref", "alt", "mean", "scale"], marker_rows)
    write_tsv(
        reference_panels.LOADINGS_NAME,
        ["marker_id", *component_names],
        [
            {
                "marker_id": marker_rows[index]["marker_id"],
                **{name: f"{float(loadings[index, pc_index]):.10g}" for pc_index, name in enumerate(component_names)},
            }
            for index in range(len(marker_rows))
        ],
    )
    write_tsv(
        reference_panels.REFERENCE_SCORES_NAME,
        ["sample_id", "population", "superpopulation", *component_names],
        [
            {
                "sample_id": sample["sample_id"],
                "population": sample.get("population", ""),
                "superpopulation": sample.get("superpopulation", ""),
                **{name: f"{float(scores[index, pc_index]):.10g}" for pc_index, name in enumerate(component_names)},
            }
            for index, sample in enumerate(samples)
        ],
    )
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    (output_dir / reference_panels.PANEL_STATS_NAME).write_text(
        json.dumps(
            {
                "sample_count": len(samples),
                "marker_count": len(marker_rows),
                "component_count": len(component_names),
                "target_marker_count": len(marker_rows),
                "built_at": now,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    (output_dir / reference_panels.MANIFEST_NAME).write_text(
        json.dumps(
            {
                "panel_id": panel_id or reference_panels.PANEL_ID,
                "title": panel_title or reference_panels.PANEL_TITLE,
                "library": panel_library or reference_panels.PANEL_LIBRARY,
                "genome_build": genome_build,
                "sample_count": len(samples),
                "marker_count": len(marker_rows),
                "component_count": len(component_names),
                "built_at": now,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
