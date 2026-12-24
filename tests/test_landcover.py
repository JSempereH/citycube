from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from citycube import AnalysisGrid, land_cover_statistics, load_land_cover
from citycube.stac import STACItem

pytest.importorskip("rasterio")

CRS = "EPSG:32633"


def _grid() -> AnalysisGrid:
    return AnalysisGrid.from_bounds((500000, 4000000, 500040, 4000040), crs=CRS, resolution_m=20)


def _tile(path: Path, values: np.ndarray) -> str:
    import rasterio
    from affine import Affine

    with rasterio.open(
        path, "w", driver="GTiff", height=4, width=4, count=1, dtype="uint8", crs=CRS,
        transform=Affine(10, 0, 500000, 0, -10, 4000040), nodata=0,
    ) as destination:
        destination.write(values.astype(np.uint8), 1)
    return str(path)


class _Catalog:
    def __init__(self, hrefs: dict[str, str]):
        self.items = [
            STACItem(name, ("esa-worldcover",), None, None, {"map": {"href": href}}, {"start_datetime": f"{name[:4]}-01-01T00:00:00Z"}, {})
            for name, href in hrefs.items()
        ]

    def search(self, **kwargs):
        return self.items


def test_land_cover_takes_the_majority_class_of_the_requested_year(tmp_path):
    # Four 2x2 blocks: built-up majority, trees, water, and no data.
    values = np.array([[50, 50, 10, 10], [50, 10, 10, 10], [80, 80, 0, 0], [80, 80, 0, 0]])
    catalog = _Catalog({"2021_a": _tile(tmp_path / "new.tif", values), "2020_a": _tile(tmp_path / "old.tif", np.full((4, 4), 40))})

    classes = load_land_cover(_grid(), catalog=catalog)

    assert classes.values.tolist() == [[50, 10], [80, 0]]
    assert load_land_cover(_grid(), year=2020, catalog=catalog).values.tolist() == [[40, 40], [40, 40]]
    with pytest.raises(ValueError, match="2019"):
        load_land_cover(_grid(), year=2019, catalog=catalog)


def test_statistics_per_land_cover_class_ignore_missing_values():
    grid = _grid()
    coords = {"y": grid.y, "x": grid.x}
    classes = xr.DataArray(np.array([[50, 50], [10, 0]], dtype=np.uint8), dims=("y", "x"), coords=coords)
    data = xr.DataArray(
        np.array([[[40.0, np.nan], [20.0, 99.0]]]), dims=("time", "y", "x"),
        coords={"time": [np.datetime64("2025-06-10", "ns")], **coords},
    )

    table = land_cover_statistics(data, classes, statistics=("count", "mean")).set_index("land_cover")

    assert list(table.index) == ["tree_cover", "built_up"]
    assert table.loc["built_up", ["cells", "count", "mean"]].tolist() == [2, 1, 40.0]
    assert table.loc["tree_cover", "mean"] == 20.0
    with pytest.raises(ValueError, match="same grid"):
        land_cover_statistics(data, classes.isel(x=[0]))
