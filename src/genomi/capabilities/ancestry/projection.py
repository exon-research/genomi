"""Estimate component scores only when the observed markers identify every axis."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np


def fit_components(panel: dict[str, Any], dosages: dict[str, float]) -> tuple[np.ndarray | None, int | None]:
    import numpy as np

    markers = list(panel["markers"])
    loadings = np.asarray(panel["loadings"], dtype=float)
    if loadings.ndim != 2 or loadings.shape[0] != len(markers):
        raise ValueError("ancestry panel PCA loadings do not match marker rows")
    z = np.zeros((len(markers),), dtype=float)
    used = np.zeros((len(markers),), dtype=bool)
    for index, marker in enumerate(markers):
        marker_id = str(marker["marker_id"])
        if marker_id not in dosages:
            continue
        scale = float(marker["scale"])
        z[index] = (float(dosages[marker_id]) - float(marker.get("mean") or 0.0)) / scale
        used[index] = True
    if used.all():
        return z @ loadings, None

    # Missing markers shrink a plain sum. Solve on the observed loadings,
    # without squaring their condition number through normal equations.
    coefficients, _, rank, _ = np.linalg.lstsq(loadings[used], z[used], rcond=None)
    if rank < loadings.shape[1]:
        return None, int(rank)
    return coefficients @ (loadings.T @ loadings), int(rank)
