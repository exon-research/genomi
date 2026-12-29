"""Estimate component scores only when the observed markers identify every axis."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np


def fit_components(panel: dict[str, Any], dosages: dict[str, float]) -> tuple[np.ndarray | None, int]:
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
    # Even complete observations can lose a component when markers were
    # dropped during liftover. Check the rank of the observed loadings.
    complete = used.all()
    observed = loadings if complete else loadings[used]
    coefficients, _, rank, _ = np.linalg.lstsq(observed, z if complete else z[used], rcond=None)
    component_count = len(panel.get("component_names") or []) or loadings.shape[1]
    if not rank or rank != component_count or rank != loadings.shape[1]:
        return None, int(rank)
    lifted_subset = (panel.get("manifest") or {}).get("dropped_marker_count")
    if complete and not lifted_subset:
        return z @ loadings, int(rank)

    # Solve before rescaling to avoid squaring the condition number in
    # normal equations. Reference scores use the original marker basis.
    gram = loadings.T @ loadings
    if lifted_subset:
        dropped = np.asarray(panel["stats"]["dropped_loading_gram"], dtype=float)
        if dropped.shape != gram.shape:
            raise ValueError("invalid ancestry panel loading scale")
        gram += dropped
    return coefficients @ gram, int(rank)
