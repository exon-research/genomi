from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...runtime.paths import ancestry_reference_panel_dir
from . import policy, source_context

JsonObject = dict[str, Any]
AUTOSOMES = frozenset(str(number) for number in range(1, 23))
PANEL_ID = source_context.PANEL_ID
PANEL_LIBRARY = source_context.PANEL_LIBRARY
PANEL_TITLE = source_context.PANEL_TITLE
SUPPORTED_BUILDS: tuple[str, ...] = policy.SUPPORTED_BUILDS
MANIFEST_NAME = "manifest.json"
SAMPLES_NAME = "samples.tsv"
MARKERS_NAME = "markers.tsv"
LOADINGS_NAME = "pca_loadings.tsv"
REFERENCE_SCORES_NAME = "reference_scores.tsv"
PANEL_STATS_NAME = "panel_stats.json"
PANEL_FILES = (
    MANIFEST_NAME,
    SAMPLES_NAME,
    MARKERS_NAME,
    LOADINGS_NAME,
    REFERENCE_SCORES_NAME,
    PANEL_STATS_NAME,
)


def panel_dir(genome_build: str = "GRCh38", root: str | Path | None = None) -> Path:
    return ancestry_reference_panel_dir(
        source_context.panel_id_for_build(genome_build), root=root
    )


def manifest_path(genome_build: str = "GRCh38", root: str | Path | None = None) -> Path:
    return panel_dir(genome_build, root) / MANIFEST_NAME


def panel_paths(
    genome_build: str = "GRCh38", root: str | Path | None = None
) -> dict[str, Path]:
    root_dir = panel_dir(genome_build, root)
    return {
        "panel_dir": root_dir,
        "manifest": root_dir / MANIFEST_NAME,
        "samples": root_dir / SAMPLES_NAME,
        "markers": root_dir / MARKERS_NAME,
        "pca_loadings": root_dir / LOADINGS_NAME,
        "reference_scores": root_dir / REFERENCE_SCORES_NAME,
        "panel_stats": root_dir / PANEL_STATS_NAME,
    }


def panel_installed(genome_build: str = "GRCh38", root: str | Path | None = None) -> bool:
    try:
        read_panel_tables(genome_build, root)
    except (OSError, PanelIntegrityError):
        return False
    return True


def list_reference_panels() -> JsonObject:
    from ...runtime.libraries import manager

    panel_records: list[JsonObject] = []
    install_actions: list[JsonObject] = []
    installed_count = 0
    for build in SUPPORTED_BUILDS:
        panel_policy = policy.panel_for_build(build)
        library = panel_policy.library
        panel_id = panel_policy.panel_id
        title = panel_policy.title
        status = manager.status(library)
        paths = panel_paths(build)
        manifest = _read_json(paths["manifest"]) if status["installed"] else None
        stats = _read_json(paths["panel_stats"]) if status["installed"] else {}
        installed = bool(status["installed"])
        if installed:
            installed_count += 1
        else:
            install_actions.append(
                {
                    "action": "install_library",
                    "library": library,
                    "install_command": status["install_command"],
                }
            )
        panel_records.append(
            {
                "panel_id": panel_id,
                "title": title,
                "library": library,
                "installed": installed,
                "status": status["status"],
                "genome_build": build,
                "method": "PCA projection and reference-neighbor context",
                "documented_source_sample_count": 3202,
                "phase3_unrelated_sample_count": 2504,
                "sample_count": _first_int(manifest, stats, "sample_count"),
                "marker_count": _first_int(manifest, stats, "marker_count"),
                "component_count": _first_int(manifest, stats, "component_count"),
                "source_urls": source_context.source_urls(),
                "label_definitions": source_context.label_definitions(),
                "limitations": source_context.limitations(),
                "install_command": status["install_command"],
                **(
                    {
                        "source_panel_id": panel_policy.source_panel_id,
                        "source_genome_build": panel_policy.source_genome_build,
                        "build_method": panel_policy.build_method,
                    }
                    if panel_policy.source_panel_id
                    else {}
                ),
            }
        )
    return {
        "status": "completed",
        "panels": panel_records,
        "summary": {
            "panel_count": len(panel_records),
            "installed_count": installed_count,
            "missing_count": len(panel_records) - installed_count,
        },
        "next_actions": install_actions,
    }


def require_panel_installed(
    genome_build: str = "GRCh38", root: str | Path | None = None
) -> None:
    paths = panel_paths(genome_build, root)
    missing = [path for name, path in paths.items() if name != "panel_dir" and not path.exists()]
    if missing:
        library = source_context.panel_library_for_build(genome_build)
        raise FileNotFoundError(f"{library} is not installed; missing {missing[0]}")


def load_panel(
    genome_build: str = "GRCh38", root: str | Path | None = None
) -> JsonObject:
    tables = read_panel_tables(genome_build, root)
    for marker in tables.markers.values():
        marker["mean"] = float(marker["mean"])
        marker["scale"] = float(marker["scale"])
    return {
        "manifest": tables.manifest,
        "stats": tables.stats,
        "markers": list(tables.markers.values()),
        "marker_ids": list(tables.markers),
        "loadings": [tables.loadings[key] for key in tables.markers],
        "samples": list(tables.samples.values()),
        "reference_scores": [tables.scores[key] for key in tables.samples],
        "component_names": tables.components,
        "paths": {key: str(value) for key, value in panel_paths(genome_build, root).items()},
    }


def _first_int(*sources: object) -> int | None:
    key = str(sources[-1]) if sources and isinstance(sources[-1], str) else ""
    candidate_sources = sources[:-1] if key else sources
    for source in candidate_sources:
        if not isinstance(source, dict):
            continue
        value = source.get(key)
        if value in (None, ""):
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _read_json(path: Path) -> JsonObject:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected a JSON object in {path.name}")
    return value


@dataclass
class PanelTables:
    manifest: JsonObject
    stats: JsonObject
    markers: dict[str, JsonObject]
    loadings: dict[str, list[float]]
    samples: dict[str, JsonObject]
    scores: dict[str, JsonObject]
    components: list[str]


class PanelIntegrityError(ValueError):
    """The installed tables cannot be joined into a consistent PCA panel."""


def _table(path: Path, key: str) -> tuple[list[str], dict[str, JsonObject]]:
    rows: dict[str, JsonObject] = {}
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        columns = reader.fieldnames or []
        if key not in columns or len(set(columns)) != len(columns):
            raise ValueError(f"missing key or repeated column in {path.name}")
        for row in reader:
            if None in row or None in row.values() or row[key].strip() in {"", "."}:
                raise ValueError(f"invalid row in {path.name}")
            if row[key] in rows:
                raise ValueError(f"duplicate {key.replace('_id', ' ID')} in {path.name}: {row[key]}")
            rows[row[key]] = row
    return columns, rows


def _components(columns: list[str]) -> list[str]:
    names = {name for name in columns if name.startswith("PC")}
    ordered = [f"PC{i + 1}" for i in range(len(names))]
    if not names or names != set(ordered):
        raise ValueError("invalid ancestry panel component names")
    return ordered


def _values(row: JsonObject, components: list[str]) -> list[float]:
    values = [float(row[name]) for name in components]
    if not all(map(math.isfinite, values)):
        raise ValueError("nonfinite ancestry panel component")
    return values


def read_panel_tables(genome_build: str, root: str | Path | None = None) -> PanelTables:
    """Validate the same labelled joins before projection, lifting and cache reuse."""
    require_panel_installed(genome_build, root)
    try:
        return _read_panel_tables(policy.normalize_build(genome_build), root)
    except (ValueError, KeyError, TypeError, OverflowError, csv.Error) as exc:
        raise PanelIntegrityError(str(exc)) from exc


def _read_panel_tables(genome_build: str, root: str | Path | None) -> PanelTables:
    paths = panel_paths(genome_build, root)
    manifest = _read_json(paths["manifest"])
    stats = _read_json(paths["panel_stats"])
    _, markers = _table(paths["markers"], "marker_id")
    sites = set()
    for marker in markers.values():
        marker["pos"] = int(marker["pos"])
        chrom = marker["chrom"].removeprefix("chr")
        if chrom not in AUTOSOMES or marker["pos"] < 1:
            raise ValueError("invalid autosomal panel position")
        ref, alt = marker["ref"].upper(), marker["alt"].upper()
        if ref == alt or not {ref, alt} <= {"A", "C", "G", "T"}:
            raise ValueError("ancestry panel markers must be biallelic SNPs")
        site = (chrom, marker["pos"], ref, alt)
        if site in sites:
            raise ValueError("duplicate ancestry panel marker")
        sites.add(site)
        if not math.isfinite(float(marker["mean"])) or not 0 < float(marker["scale"]) < math.inf:
            raise ValueError("invalid ancestry marker mean or scale")
    columns, weights = _table(paths["pca_loadings"], "marker_id")
    components = _components(columns)
    missing = markers.keys() - weights.keys()
    if missing:
        raise ValueError(f"panel loadings missing marker IDs: {sorted(missing)[:3]}")
    if weights.keys() != markers.keys():
        raise ValueError("panel loadings include unknown marker IDs")
    _, samples = _table(paths["samples"], "sample_id")
    columns, scores = _table(paths["reference_scores"], "sample_id")
    if not samples or samples.keys() != scores.keys() or _components(columns) != components:
        raise ValueError("inconsistent ancestry sample IDs or score components")
    for key, row in scores.items():
        if any(row.get(label) != samples[key].get(label) for label in ("population", "superpopulation")):
            raise ValueError("inconsistent reference population labels")
        row["scores"] = _values(row, components)
    for counts in (manifest, stats):
        if counts.get("genome_build", genome_build) != genome_build:
            raise ValueError("ancestry panel build mismatch")
        for key, expected in (
            ("marker_count", len(markers)), ("lifted_marker_count", len(markers)),
            ("sample_count", len(samples)), ("component_count", len(components)),
        ):
            if counts.get(key, expected) != expected:
                raise ValueError(f"ancestry panel {key} does not match the tables")
    dropped = manifest.get("dropped_marker_count", 0)
    if not isinstance(dropped, int) or dropped < 0 or stats.get("dropped_marker_count", 0) != dropped:
        raise ValueError("inconsistent ancestry panel dropped marker count")
    loadings = {key: _values(row, components) for key, row in weights.items()}
    return PanelTables(manifest, stats, markers, loadings, samples, scores, components)


def has_loading_scale(manifest: JsonObject, stats: JsonObject) -> bool:
    """A partial lift needs the omitted rows' contribution to every component."""
    if not manifest.get("dropped_marker_count"):
        return True
    gram = stats.get("dropped_loading_gram")
    if not isinstance(gram, list) or not gram:
        return False
    size = int(manifest.get("component_count") or stats.get("component_count") or len(gram))
    if len(gram) != size or not all(
        isinstance(row, list) and len(row) == size
        and all(isinstance(value, (int, float)) and math.isfinite(value) for value in row)
        for row in gram
    ):
        return False
    import numpy as np

    # A matrix of loading inner products is symmetric positive semidefinite.
    # A small lift can have exact zero eigenvalues, so allow roundoff on
    # the scale of the largest entry and the dimension of the eigensystem.
    matrix = np.asarray(gram, dtype=float)
    scale = float(np.max(np.abs(matrix)))
    if not scale:
        return True
    matrix /= scale
    tolerance = 16 * size * np.finfo(float).eps
    if np.max(np.abs(matrix - matrix.T)) > tolerance:
        return False
    try:
        return bool(np.linalg.eigvalsh((matrix + matrix.T) / 2)[0] >= -tolerance)
    except np.linalg.LinAlgError:
        return False
