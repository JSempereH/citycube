"""Defects found by the December 2026 audit: tile selection, OpenAQ, Sentinel-2 clouds and composites."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

import citycube as cc
from citycube import AOI, AnalysisGrid, AnalysisRequest, AnalysisWorkflow, ProductRef, select_product_refs
from citycube.catalog import drop_redundant_tiles
from citycube.harmonization.spatial import harmonize_spatial
from citycube.providers.openaq import OpenAQInterpolationConfig, OpenAQProvider
from citycube.workflow import adapters

AREA = AOI(13.2, 52.4, 13.5, 52.6)


def tile(name, day, box, cloud=5.0):
    west, south, east, north = box
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    metadata = {"geometry": {"type": "Polygon", "coordinates": [ring]}}
    if cloud is not None:
        metadata["attributes"] = {"cloudCover": cloud}
    return ProductRef(product_id=name, name=name, product_type="S2MSI2A", start_datetime=f"2026-08-{day:02d}T10:00:00Z",
                      end_datetime=None, timeliness=None, online=True, download_url="", metadata=metadata)


WHOLE, WEST, EAST = (13.0, 52.0, 14.0, 53.0), (13.0, 52.0, 13.35, 53.0), (13.3, 52.0, 14.0, 53.0)


def test_redundant_tiles_are_dropped_but_needed_ones_stay():
    products = [tile("sliver", 1, (13.0, 52.0, 13.22, 53.0)), tile("whole", 1, WHOLE), tile("copy", 1, WHOLE), tile("west", 2, WEST), tile("east", 2, EAST)]
    assert [p.name for p in drop_redundant_tiles(products, AREA)] == ["copy", "west", "east"]


def test_tiles_without_a_footprint_are_never_judged_redundant():
    products = [tile("a", 1, WHOLE), tile("b", 1, WHOLE)]
    products[1].metadata.pop("geometry")
    assert len(drop_redundant_tiles(products, AREA)) == 2


@pytest.mark.parametrize("clouds", [(1.0, 50.0), (None, None)])
def test_the_limit_never_cuts_a_pass(clouds):
    products = [tile(f"{side}{day}", day, box, None if cloud is None else cloud + day)
                for day in (1, 2, 3) for side, box, cloud in (("w", WEST, clouds[0]), ("e", EAST, clouds[1]))]
    chosen = select_product_refs(products, limit=5)
    days = [p.start_datetime for p in chosen]
    assert len(chosen) == 4 and all(days.count(day) == 2 for day in days)


def test_a_limit_below_one_pass_still_returns_something():
    assert len(select_product_refs([tile("w", 1, WEST), tile("e", 1, EAST)], limit=1)) == 1


GRID = AnalysisGrid.from_bounds((380000, 5810000, 390000, 5820000), crs="EPSG:32633", resolution_m=1000)
NOON = np.array(["2026-01-01T10"], "datetime64[ns]")


def stations(x, y, values):
    from pyproj import Transformer

    longitude, latitude = Transformer.from_crs("EPSG:32633", "EPSG:4326", always_xy=True).transform(x, y)
    return xr.Dataset(
        {"NO2": (("station", "time"), np.array(values, dtype=float)[:, None], {"units": "ug/m3"})},
        coords={"station": [str(i) for i in range(len(x))], "time": NOON, "latitude": ("station", latitude), "longitude": ("station", longitude)},
        attrs={"analysis_shape": "station_table", "crs": "EPSG:4326"},
    )


X, Y = [383000, 386000, 384000], [5813000, 5815000, 5818000]


@pytest.mark.parametrize("extra", [(388000, 5812000, np.nan), (430000, 5815000, 10000.0)], ids=["silent", "too far"])
def test_a_silent_or_distant_station_changes_nothing(extra):
    config = OpenAQInterpolationConfig(max_distance_m=15000)
    alone = OpenAQProvider.interpolate_to_grid(stations(X, Y, [10, 20, 30]), GRID, NOON, config=config)
    joined = OpenAQProvider.interpolate_to_grid(stations([*X, extra[0]], [*Y, extra[1]], [10, 20, 30, extra[2]]), GRID, NOON, config=config)
    assert np.isfinite(alone["NO2"]).all()
    for name in alone.data_vars:
        np.testing.assert_allclose(joined[name].values, alone[name].values)


def test_coarse_masks_follow_the_majority_and_classes_are_not_averaged():
    y, x = np.arange(20)[::-1] * 100.0 + 50, np.arange(20) * 100.0 + 50
    clear = np.zeros((1, 20, 20), bool)
    clear[:, :, :13] = True  # west cells clear, east cells 30 % clear
    source = xr.Dataset({"valid_mask": (("time", "y", "x"), clear), "SCL": (("time", "y", "x"), np.where(clear, 4.0, 9.0))},
                        coords={"time": NOON, "y": y, "x": x}, attrs={"crs": "EPSG:32633"})
    target = xr.Dataset({"lst": (("time", "y", "x"), np.zeros((1, 2, 2)))}, coords={"time": NOON, "y": [1500.0, 500.0], "x": [500.0, 1500.0]}, attrs={"crs": "EPSG:32633"})
    for crs in ("EPSG:32633", "EPSG:25833"):  # the same grid, with and without the reprojection path
        result = harmonize_spatial(target.assign_attrs(crs=crs), source)
        assert result["valid_mask"].dtype == bool
        assert result["valid_mask"].values[0].tolist() == [[True, False], [True, False]]
        assert set(np.unique(result["SCL"])) <= {4.0, 9.0}


DAYS = np.array(["2026-08-01T10", "2026-08-11T10", "2026-08-21T10"], "datetime64[ns]")


def run_workflow(monkeypatch, tmp_path, **options):
    """A request whose Sentinel-2 tiles are synthetic: ground everywhere, cloud on the west third of the first."""

    fine = AnalysisGrid.from_bounds((380000, 5810000, 392000, 5822000), crs="EPSG:32633", resolution_m=100)
    coarse = AnalysisGrid.from_bounds((380000, 5810000, 392000, 5822000), crs="EPSG:32633", resolution_m=1000)
    ground = np.random.default_rng(0).uniform(0.2, 0.5, (fine.height, fine.width)).astype("float32")

    def read(reference, grid):
        cloudy = np.zeros(ground.shape, bool)
        if reference.name == "0":
            cloudy[:, :40] = True
        bands = {band: (("time", "y", "x"), np.where(cloudy, 0.9, value)[None].astype("float32")) for band, value in
                 {"B02": 0.05, "B03": 0.08, "B04": 0.1, "B08": ground, "B11": 0.2, "B12": 0.15}.items()}
        data = xr.Dataset({**bands, "SCL": (("time", "y", "x"), np.where(cloudy, 9.0, 4.0)[None].astype("float32"))},
                          coords={"time": [DAYS[int(reference.name)]], "y": grid.y, "x": grid.x}, attrs={"crs": grid.crs, "grid_id": grid.grid_id})
        data["valid_mask"] = cc.scl_valid_mask(data["SCL"])
        return data

    monkeypatch.setattr(adapters, "read_s2_l2a_cog", read)
    request = AnalysisRequest(aoi=AREA, start="2026-08-01", end="2026-08-31", sensors=("sentinel3", "sentinel2"), grid=fine,
                              predictor_grid=fine, thermal_grid=coarse, sentinel2_source="stac_cog", **options)
    context = adapters.AcquisitionContext(request=request, output_dir=tmp_path, downloader_factory=lambda: None)
    monkeypatch.setattr(context, "subset", lambda sensor, reference, build, **_: build()[0])
    optical = adapters.Sentinel2Adapter().acquire([tile(str(i), i + 1, WHOLE) for i in range(3)], context)
    lst = xr.Dataset({"lst": (("time", "y", "x"), np.random.default_rng(1).normal(30, 2, (3, coarse.height, coarse.width)), {"units": "degC"})},
                     coords={"time": DAYS, "y": coarse.y, "x": coarse.x}, attrs={"crs": coarse.crs, "grid_id": coarse.grid_id})
    return AnalysisWorkflow(request).run({"sentinel3": lst, "sentinel2": optical})


def test_cloudy_sentinel2_pixels_never_become_predictors(monkeypatch, tmp_path):
    result = run_workflow(monkeypatch, tmp_path)
    fine, coarse = result.predictors["sentinel2"]["NDVI"], result.cube["NDVI"]
    assert fine.isel(time=0, x=slice(0, 40)).isnull().all() and fine.isel(time=0, x=slice(40, None)).notnull().all()
    assert coarse.isel(time=0, x=slice(0, 4)).isnull().all() and coarse.isel(time=0, x=slice(4, None)).notnull().all()
    assert fine.isel(time=1).notnull().all()


@pytest.mark.parametrize("method", ["median", "mean"])
def test_a_composite_runs_and_serves_every_scene(monkeypatch, tmp_path, method):
    result = run_workflow(monkeypatch, tmp_path, s2_composite_method=method)
    assert result.predictors["sentinel2"].sizes["time"] == 1
    assert result.cube["NDVI"].notnull().all()  # the clouded third comes from the other dates
    assert (result.cube["sentinel2_matched_time"] == DAYS[1]).all()
    downscaled = cc.downscale_per_scene(result.cube, result.predictors["sentinel2"], predictors=["NDVI"], model="linear")
    assert downscaled.sizes["time"] == 3


def test_a_composite_below_the_minimum_observations_is_empty_there(monkeypatch, tmp_path):
    result = run_workflow(monkeypatch, tmp_path, s2_composite_method="median", s2_min_observations=3)
    ndvi = result.predictors["sentinel2"]["NDVI"].isel(time=0)
    assert ndvi.isel(x=slice(0, 40)).isnull().all() and ndvi.isel(x=slice(40, None)).notnull().all()
