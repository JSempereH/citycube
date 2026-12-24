"""Prediction intervals for per-scene downscaling, from each scene's own cells.

A model fitted on one scene cannot be calibrated on other days: its errors
change with the scene. Each scene is therefore fitted twice more, hiding one
half of a checkerboard of 5 x 5 coarse cells and then the other, so every
coarse cell gets an error from a model that never saw it. The 90th percentile
of those errors is the half-width at the coarse scale.

That is too narrow on the fine grid, where there is variation a coarse cell
cannot show. ``FINE_SCALE_FACTOR`` widens it; it was measured against Landsat
(``scripts/validate_multicity_landsat.py``): 8 city-months, 12 same-morning
scenes, Sentinel-3 at 1 km to 100 m with ``local_trees``. Fitted on seven
cities, the factor covered 89 % of the eighth's cells on average, 71 to 100 %
scene by scene. Other sensors, resolutions or models have not been measured.
"""

from __future__ import annotations

from typing import Callable

import numpy as np
import xarray as xr

from ..cube import CubeValidationError

COVERAGE_TARGET = 0.9
FINE_SCALE_FACTOR = 1.7
# Side of the checkerboard blocks, in coarse cells.
BLOCK_CELLS = 5
MIN_RESIDUALS = 30


def scene_half_width(scene: xr.Dataset, target: str, predict: Callable[[xr.Dataset], xr.DataArray], crs: str) -> float:
    """Half-width of the ``COVERAGE_TARGET`` interval of one scene at the coarse scale.

    ``predict`` fits on the coarse scene it is given and returns the fine map.
    NaN when too few cells can be predicted out of sample.
    """

    from .consistency import reaggregate_to_target

    rows, cols = np.indices((scene.sizes["y"], scene.sizes["x"]))
    fold = (rows // BLOCK_CELLS + cols // BLOCK_CELLS) % 2
    observed = scene[target].assign_attrs(crs=scene.attrs.get("crs", crs))
    errors = []
    for held in (0, 1):
        hidden = xr.DataArray(fold == held, dims=("y", "x"), coords={"y": scene.y, "x": scene.x})
        try:
            fine = predict(scene.assign({target: scene[target].where(~hidden)}))
        except CubeValidationError:
            continue
        coarse = reaggregate_to_target(fine.assign_attrs(crs=crs), observed)
        difference = (coarse.values - observed.values)[..., fold == held]
        errors.append(np.abs(difference[np.isfinite(difference)]))
    values = np.concatenate(errors) if errors else np.empty(0)
    if values.size < MIN_RESIDUALS:
        return float("nan")
    level = min(1.0, np.ceil((values.size + 1) * COVERAGE_TARGET) / values.size)
    return float(np.quantile(values, level, method="higher"))
