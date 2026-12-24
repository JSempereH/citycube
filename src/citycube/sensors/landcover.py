"""Land cover from ESA WorldCover, to read temperatures by type of surface.

WorldCover is a global 10 m classification for 2020 and 2021, read in place
from Planetary Computer's cloud-optimized GeoTIFFs (no account needed; assets
are signed with the ``landsat`` extra's ``planetary-computer``). It is
licensed CC BY 4.0: credit "ESA WorldCover project" in anything published.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import xarray as xr

from ..cube import AnalysisGrid
from ..stac import STACCatalog
from .cog import read_cog_to_grid, sign_href
from .terrain import grid_lonlat_bounds

WORLDCOVER_ENDPOINT = "https://planetarycomputer.microsoft.com/api/stac/v1"
WORLDCOVER_COLLECTION = "esa-worldcover"
WORLDCOVER_YEARS = (2020, 2021)
WORLDCOVER_CLASSES: dict[int, str] = {
    10: "tree_cover",
    20: "shrubland",
    30: "grassland",
    40: "cropland",
    50: "built_up",
    60: "bare_or_sparse_vegetation",
    70: "snow_and_ice",
    80: "permanent_water",
    90: "herbaceous_wetland",
    95: "mangroves",
    100: "moss_and_lichen",
}


def load_land_cover(grid: AnalysisGrid, *, year: int = 2021, catalog: Any | None = None) -> xr.DataArray:
    """The most common WorldCover class of each cell of ``grid`` (0 where there is none).

    A 100 m cell holds about a hundred 10 m pixels, often of several classes:
    the value is the majority one, so small features such as street trees
    inside a built-up cell do not appear.
    """

    if year not in WORLDCOVER_YEARS:
        raise ValueError(f"WorldCover exists for {WORLDCOVER_YEARS}, not {year}")
    catalog = catalog or STACCatalog(WORLDCOVER_ENDPOINT)
    items = catalog.search(collections=[WORLDCOVER_COLLECTION], bbox=list(grid_lonlat_bounds(grid)), limit=100)
    items = [item for item in items if str(item.properties.get("start_datetime", "")).startswith(str(year))]
    if not items:
        raise ValueError(f"No WorldCover {year} tiles intersect grid {grid.grid_id}")
    classes = np.zeros((grid.height, grid.width), dtype=np.uint8)
    for item in sorted(items, key=lambda item: item.item_id):
        tile = read_cog_to_grid(sign_href(item.assets["map"]["href"]), grid, resampling="mode", nodata=0)
        classes = np.where(classes != 0, classes, np.nan_to_num(tile).astype(np.uint8))
    return xr.DataArray(
        classes, dims=("y", "x"), coords={"y": grid.y, "x": grid.x}, name="land_cover",
        attrs={
            "crs": grid.crs,
            "source": f"ESA WorldCover {year}",
            "flag_values": list(WORLDCOVER_CLASSES),
            "flag_meanings": " ".join(WORLDCOVER_CLASSES.values()),
        },
    )
