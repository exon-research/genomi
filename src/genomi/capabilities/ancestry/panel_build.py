"""Local panel-build helpers for the ancestry capability.

The canonical 1000G 30x panel is built on GRCh38 by the external
``genomi-ancestry-panel`` project and distributed as a release tarball
(see ``scripts/install_for_agents.py``). The GRCh37 variant is produced
here, locally, by lifting the GRCh38 panel's marker coordinates across via
``genomi.runtime.liftover``. The PCA loadings and reference sample scores
are coordinate-free, so they are reused verbatim against the lifted
marker IDs.

This module is invoked from the installer; query-time selection of which
panel to use for a given Active Genome Index is handled separately.
"""

from __future__ import annotations

import csv
import json
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ...runtime.liftover import LiftoverConfigurationError, get_liftover
from ...runtime.paths import ancestry_reference_panel_dir
from . import reference_panels, source_context


class PanelBuildError(RuntimeError):
    """Raised when a local panel build cannot proceed."""


def build_grch37_panel_from_grch38(
    *,
    force: bool = False,
    root: str | Path | None = None,
) -> dict[str, Any]:
    """Produce the GRCh37 panel by lifting the installed GRCh38 panel.

    Requires the ``ancestry-1000g-30x-grch38`` panel and the
    ``liftover-chains`` library to be installed first. The output panel
    is written to ``<genomi-home>/reference/ancestry/1000g_30x_grch37/``
    with the same file layout as the source panel; only ``markers.tsv``
    (chrom + pos + marker_id) and ``pca_loadings.tsv`` (joined by
    marker_id) change. ``samples.tsv`` and ``reference_scores.tsv`` are
    coordinate-free and copied verbatim.

    Drop unmapped and strand-flipped markers and every source of a target
    marker ID collision from both tables. Counts and the source-panel
    pointer are recorded in the new manifest.
    """

    source_dir = ancestry_reference_panel_dir(source_context.PANEL_ID_GRCH38, root=root)
    target_dir = ancestry_reference_panel_dir(source_context.PANEL_ID_GRCH37, root=root)

    source_paths = _expected_panel_paths(source_dir)
    missing_source = [path for path in source_paths.values() if not path.exists()]
    if missing_source:
        raise PanelBuildError(
            f"{source_context.PANEL_LIBRARY_GRCH38} is not installed; "
            f"missing {missing_source[0]}. Install with: "
            f"genomi install --libraries {source_context.PANEL_LIBRARY_GRCH38}"
        )

    target_paths = _expected_panel_paths(target_dir)
    if not force and _cached_panel_is_usable(target_paths):
        return {
            "status": "cached",
            "panel_id": source_context.PANEL_ID_GRCH37,
            "title": source_context.PANEL_TITLE_GRCH37,
            "library": source_context.PANEL_LIBRARY_GRCH37,
            "genome_build": "GRCh37",
            "panel_dir": str(target_dir),
            "source_panel_id": source_context.PANEL_ID_GRCH38,
        }

    # Use the same library root as the panel files. The central library manager
    # materializes derived-panel dependencies under this root before calling us.
    try:
        lifter = get_liftover("GRCh38", "GRCh37", root=root)
    except LiftoverConfigurationError as exc:
        raise PanelBuildError(
            f"liftover-chains library is required to build the GRCh37 ancestry panel: {exc}"
        ) from exc

    target_dir.mkdir(parents=True, exist_ok=True)

    try:
        markers, marker_id_remap, dropped = _lift_markers(source_paths["markers"], lifter)
        dropped_gram = _write_pca_loadings(
            source_paths["pca_loadings"], target_paths["pca_loadings"], marker_id_remap,
            {row["marker_id"] for row in dropped},
        )
    except reference_panels.DuplicateMarkerError as exc:
        raise PanelBuildError(str(exc)) from exc
    _write_markers(target_paths["markers"], markers)
    shutil.copyfile(source_paths["samples"], target_paths["samples"])
    shutil.copyfile(source_paths["reference_scores"], target_paths["reference_scores"])

    source_manifest = _read_json(source_paths["manifest"])
    source_stats = _read_json(source_paths["panel_stats"])
    drop_summary = {
        "dropped_marker_count": len(dropped),
        "dropped_reasons": _summarize_drop_reasons(dropped),
    }
    manifest = _build_manifest(source_manifest, len(markers), drop_summary)
    stats = _build_stats(source_stats, len(markers), drop_summary)
    if dropped_gram is not None:
        stats["dropped_loading_gram"] = dropped_gram
    _write_json(target_paths["manifest"], manifest)
    _write_json(target_paths["panel_stats"], stats)

    return {
        "status": "completed",
        "panel_id": source_context.PANEL_ID_GRCH37,
        "library": source_context.PANEL_LIBRARY_GRCH37,
        "genome_build": "GRCh37",
        "panel_dir": str(target_dir),
        "source_panel_id": source_context.PANEL_ID_GRCH38,
        "source_panel_dir": str(source_dir),
        "marker_count": len(markers),
        **drop_summary,
        "files": {name: str(path) for name, path in target_paths.items()},
    }


def _expected_panel_paths(panel_dir: Path) -> dict[str, Path]:
    return {
        "manifest": panel_dir / reference_panels.MANIFEST_NAME,
        "samples": panel_dir / reference_panels.SAMPLES_NAME,
        "markers": panel_dir / reference_panels.MARKERS_NAME,
        "pca_loadings": panel_dir / reference_panels.LOADINGS_NAME,
        "reference_scores": panel_dir / reference_panels.REFERENCE_SCORES_NAME,
        "panel_stats": panel_dir / reference_panels.PANEL_STATS_NAME,
    }


def _cached_panel_is_usable(paths: dict[str, Path]) -> bool:
    if not all(path.exists() for path in paths.values()):
        return False
    if not reference_panels.has_loading_scale(_read_json(paths["manifest"]), _read_json(paths["panel_stats"])):
        return False
    # Check the actual join keys, including panels built before collisions
    # were excluded, without materializing the numeric loading matrix.
    try:
        missing = {
            row["marker_id"] for row in reference_panels.marker_table_rows(paths["markers"])
        }
        for row in reference_panels.marker_table_rows(paths["pca_loadings"]):
            missing.discard(row["marker_id"])
    except reference_panels.DuplicateMarkerError:
        return False
    return not missing


def _lift_markers(
    markers_path: Path, lifter: Any
) -> tuple[list[dict[str, Any]], dict[str, str], list[dict[str, Any]]]:
    lifted: list[dict[str, Any]] = []
    remap: dict[str, str] = {}
    dropped: list[dict[str, Any]] = []
    for row in reference_panels.marker_table_rows(markers_path):
        old_marker_id = row["marker_id"]
        full = lifter.lift_position_full(row["chrom"], int(row["pos"]))
        if full is None:
            dropped.append({"marker_id": old_marker_id, "reason": "unmapped"})
            continue
        target_chrom, target_pos, strand = full
        if strand != "+":
            dropped.append({"marker_id": old_marker_id, "reason": "strand_flipped"})
            continue
        new_marker_id = _make_marker_id(target_chrom, target_pos, row["ref"], row["alt"])
        lifted.append(
            {
                "marker_id": new_marker_id,
                "chrom": target_chrom,
                "pos": target_pos,
                "ref": row["ref"],
                "alt": row["alt"],
                "mean": row["mean"],
                "scale": row["scale"],
            }
        )
        remap[old_marker_id] = new_marker_id

    # Separate forward lifts can still converge. No source loading has
    # precedence, so discard the entire group, including its first member.
    collisions = {key for key, count in Counter(remap.values()).items() if count > 1}
    if collisions:
        lifted = [row for row in lifted if row["marker_id"] not in collisions]
        colliding_sources = [key for key, target in remap.items() if target in collisions]
        for source_id in colliding_sources:
            del remap[source_id]
            dropped.append({"marker_id": source_id, "reason": "target_marker_collision"})
    return lifted, remap, dropped


def _make_marker_id(chrom: str, pos: int, ref: str, alt: str) -> str:
    # Source panel stores chrom without "chr" prefix (e.g. "1", "X").
    # Liftover preserves the caller's prefix style, so chrom comes back
    # without "chr" here; assert defensively in case that ever changes.
    bare_chrom = chrom[3:] if chrom.startswith("chr") else chrom
    return f"{bare_chrom}:{pos}:{ref}:{alt}"


def _write_markers(path: Path, markers: list[dict[str, Any]]) -> None:
    fieldnames = ["marker_id", "chrom", "pos", "ref", "alt", "mean", "scale"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, delimiter="\t", fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        for row in markers:
            writer.writerow(row)


def _write_pca_loadings(
    source: Path, target: Path, marker_id_remap: dict[str, str], dropped_ids: set[str]
) -> list[list[float]] | None:
    with source.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        rows = list(reference_panels.unique_marker_rows(reader, source))
        fieldnames = reader.fieldnames or ["marker_id"]
    missing = (marker_id_remap.keys() | dropped_ids) - {row["marker_id"] for row in rows}
    if missing:
        raise PanelBuildError(f"panel loadings missing marker IDs: {sorted(missing)[:3]}")
    dropped_gram = None
    if dropped_ids:
        import numpy as np

        # The copied reference scores still include these markers. Their
        # contribution to the full loading Gram matrix is only PCs x PCs.
        dropped = np.asarray([
            reference_panels.component_values(row) for row in rows if row["marker_id"] in dropped_ids
        ])
        gram = dropped.T @ dropped
        if not gram.size or not np.isfinite(gram).all():
            raise PanelBuildError("invalid ancestry panel loading scale")
        dropped_gram = gram.tolist()
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, delimiter="\t", fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            new_marker_id = marker_id_remap.get(row["marker_id"])
            if new_marker_id is None:
                continue
            new_row = dict(row)
            new_row["marker_id"] = new_marker_id
            writer.writerow(new_row)
    return dropped_gram


def _build_manifest(
    source_manifest: dict[str, Any], marker_count: int, drop_summary: dict[str, Any]
) -> dict[str, Any]:
    manifest = dict(source_manifest)
    manifest.update(
        {
            "panel_id": source_context.PANEL_ID_GRCH37,
            "library": source_context.PANEL_LIBRARY_GRCH37,
            "genome_build": "GRCh37",
            "marker_count": marker_count,
            "built_at": _utc_now(),
            "source_panel_id": source_context.PANEL_ID_GRCH38,
            "source_genome_build": "GRCh38",
            "lifted_with": "UCSC hg38ToHg19 chain (pyliftover)",
            "lifted_marker_count": marker_count,
            **drop_summary,
            "files": {
                "markers": reference_panels.MARKERS_NAME,
                "panel_stats": reference_panels.PANEL_STATS_NAME,
                "pca_loadings": reference_panels.LOADINGS_NAME,
                "reference_scores": reference_panels.REFERENCE_SCORES_NAME,
                "samples": reference_panels.SAMPLES_NAME,
            },
        }
    )
    return manifest


def _build_stats(
    source_stats: dict[str, Any], marker_count: int, drop_summary: dict[str, Any]
) -> dict[str, Any]:
    stats = dict(source_stats)
    stats.update(
        {
            "panel_id": source_context.PANEL_ID_GRCH37,
            "genome_build": "GRCh37",
            "marker_count": marker_count,
            "source_panel_id": source_context.PANEL_ID_GRCH38,
            "source_genome_build": "GRCh38",
            **drop_summary,
        }
    )
    return stats


def _summarize_drop_reasons(dropped: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in dropped:
        reason = entry.get("reason", "unknown")
        counts[reason] = counts.get(reason, 0) + 1
    return counts


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _utc_now() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
