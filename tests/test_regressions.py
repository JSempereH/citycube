"""Regression tests for defects found by reviewing the library module by module."""

import json

import numpy as np
import pytest
import xarray as xr

from citycube.downscale.per_scene import PER_SCENE_MODELS, DownscaleSpec, downscale_per_scene
from citycube.harmonization.spatial import harmonize_spatial
from citycube.providers import OpenAQProvider
from citycube.storage import open_zarr, write_netcdf, write_zarr


def _scene(n, resolution, *, seed=0, times=1, missing=False):
    rng = np.random.default_rng(seed)
    centres = (np.arange(n) + 0.5) * resolution
    shape = (times, n, n)

    def values():
        return np.full(shape, np.nan) if missing else rng.random(shape)

    return xr.Dataset(
        {"NDVI": (("time", "y", "x"), values()), "NDBI": (("time", "y", "x"), values())},
        coords={
            "time": np.datetime64("2025-07-01T10:00", "ns") + np.arange(times) * np.timedelta64(1, "D"),
            "y": centres[::-1],
            "x": centres,
        },
        attrs={"crs": "EPSG:32633"},
    )


def _coarse(times=1):
    coarse = _scene(12, 1000, times=times)
    coarse["lst"] = 30 - 5 * coarse.NDVI
    coarse.lst.attrs["units"] = "degC"
    return coarse


@pytest.mark.parametrize("chunks", ["auto", None])
def test_writing_a_lazily_opened_store_over_itself_keeps_the_data(tmp_path, chunks):
    pytest.importorskip("zarr")
    store = tmp_path / "cube.zarr"
    write_zarr(xr.Dataset({"a": (("time", "y", "x"), np.ones((2, 20, 20)))}, coords={"time": [0, 1]}), store)
    write_zarr(open_zarr(store, chunks=chunks), store)
    assert float(open_zarr(store, chunks=None).a.sum()) == 800.0
    assert [path.name for path in tmp_path.iterdir()] == ["cube.zarr"]


def test_a_failed_overwrite_leaves_the_previous_store(tmp_path):
    pytest.importorskip("zarr")
    store = tmp_path / "cube.zarr"
    write_zarr(xr.Dataset({"a": ("x", np.ones(3))}), store)
    with pytest.raises((TypeError, ValueError)):
        write_zarr(xr.Dataset({"a": ("x", np.array([object(), object()]))}), store)
    assert float(open_zarr(store, chunks=None).a.sum()) == 3.0
    assert [path.name for path in tmp_path.iterdir()] == ["cube.zarr"]


def test_writing_a_lazily_opened_netcdf_over_itself_keeps_the_data(tmp_path):
    path = tmp_path / "cube.nc"
    write_netcdf(xr.Dataset({"a": (("y", "x"), np.ones((20, 20)))}), path)
    with xr.open_dataset(path) as lazy:
        write_netcdf(lazy, path)
    with xr.open_dataset(path) as stored:
        assert float(stored.a.sum()) == 400.0


def test_downscale_spec_from_an_empty_mapping_matches_the_defaults():
    assert DownscaleSpec.from_dict({}) == DownscaleSpec()


@pytest.mark.parametrize("model", sorted(PER_SCENE_MODELS))
def test_predicting_where_every_predictor_is_missing_returns_no_support(model):
    pytest.importorskip("sklearn")
    if model == "xgboost":
        pytest.importorskip("xgboost")
    fitted = PER_SCENE_MODELS[model](_coarse(), target="lst", predictors=("NDVI", "NDBI"), min_samples=30)
    result = fitted.predict(_scene(120, 100, missing=True))
    assert int(result.downscaled_support.sum()) == 0
    assert np.isnan(result.lst_downscaled.values).all()


@pytest.mark.parametrize("model", ["local_trees", "linear"])
def test_predicting_with_a_window_that_has_no_fine_data(model):
    pytest.importorskip("sklearn")
    fitted = PER_SCENE_MODELS[model](_coarse(), target="lst", predictors=("NDVI", "NDBI"), min_samples=30)
    fine = _scene(120, 100, seed=1)
    fine["NDVI"][:, :, 60:] = np.nan  # an acquisition that only covers the western half
    result = fitted.predict(fine)
    assert int(result.downscaled_support.sum()) == 120 * 60


def test_per_scene_skips_a_scene_without_fine_data_and_keeps_the_others():
    pytest.importorskip("sklearn")
    cube = _coarse(times=2)
    cube["sentinel2_matched_time"] = ("time", cube.time.values)
    fine = _scene(120, 100, seed=1, times=2)
    fine["NDVI"][1] = np.nan
    result = downscale_per_scene(cube, fine, predictors=("NDVI", "NDBI"), model="local_trees")
    assert result.sizes["time"] == 1
    assert len(result.attrs["downscaling_skipped_scenes"]) == 1


def test_openaq_converts_gas_mixing_ratios_to_the_documented_unit(tmp_path):
    def measurement(location, unit, value, name="no2"):
        return {
            "location_id": location, "value": value, "parameter": {"name": name, "units": unit},
            "period": {"datetimeFrom": {"utc": "2025-07-01T10:00:00Z"}},
        }

    path = tmp_path / "openaq.json"
    path.write_text(json.dumps({
        "locations": [{"id": i, "coordinates": {"latitude": 52.5, "longitude": 13.4 + i / 100}} for i in (1, 2, 3)],
        "measurements": [
            measurement(1, "µg/m³", 40.0), measurement(2, "ppm", 0.02), measurement(3, "ppb", 10.0),
            measurement(1, "particles/cm³", 7.0, "pm25"), measurement(2, "µg/m³", 12.0, "pm25"),
            measurement(3, "µg/m³", -999.0, "pm25"),
        ],
    }))
    with pytest.warns(UserWarning, match="particles"):
        stations = OpenAQProvider().open(path)
    molar_mass = 46.0055
    np.testing.assert_allclose(stations.NO2.values[:, 0], [40.0, 20 * molar_mass / 24.45, 10 * molar_mass / 24.45], rtol=1e-6)
    assert stations.NO2.attrs["units"] == "ug/m3"
    np.testing.assert_allclose(stations["PM2.5"].values[:, 0], [np.nan, 12.0, np.nan])


def test_regridding_averages_a_finer_projected_source_onto_a_geographic_grid():
    pyproj = pytest.importorskip("pyproj")
    pytest.importorskip("rasterio")
    target = xr.Dataset(
        {"a": (("time", "y", "x"), np.zeros((1, 3, 3)))},
        coords={"time": [0], "y": [52.515, 52.505, 52.495], "x": [13.395, 13.405, 13.415]},
        attrs={"crs": "EPSG:4326"},
    )
    transformer = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:32633", always_xy=True)
    west, south = transformer.transform(13.39, 52.49)
    east, north = transformer.transform(13.42, 52.52)
    x = np.arange(west - 200, east + 200, 10.0)
    y = np.arange(north + 200, south - 200, -10.0)
    stripes = np.broadcast_to((np.arange(x.size) % 2) * 100.0, (1, y.size, x.size)).copy()
    source = xr.Dataset({"v": (("time", "y", "x"), stripes)}, coords={"time": [0], "y": y, "x": x}, attrs={"crs": "EPSG:32633"})
    np.testing.assert_allclose(harmonize_spatial(target, source).v.values, 50.0, atol=2.0)


def test_gridded_auxiliary_data_is_cut_to_the_requested_period(tmp_path):
    from citycube.config import AOI
    from citycube.workflow.request import AnalysisRequest
    from citycube.workflow.runner import AnalysisWorkflow

    request = AnalysisRequest(aoi=AOI(13.3, 52.4, 13.5, 52.6), start="2025-01-30", end="2025-02-02", sensors=("sentinel3",))
    days = ["2025-01-01T12", "2025-01-30T00", "2025-02-02T23", "2025-02-28T12"]
    cube = xr.Dataset({"t": ("time", np.arange(4.0))}, coords={"time": np.array(days, dtype="datetime64[ns]")})
    np.testing.assert_array_equal(AnalysisWorkflow(request)._within_period(cube).t.values, [1.0, 2.0])


def test_every_map_of_a_result_can_be_exported_without_setting_a_crs():
    from citycube.config import AOI
    from citycube.thermal import heat_hazard_metrics
    from citycube.workflow.request import AnalysisRequest
    from citycube.workflow.runner import AnalysisWorkflow

    cube = _coarse()[["lst"]]
    cube.lst.attrs.pop("crs", None)
    request = AnalysisRequest(aoi=AOI(13.3, 52.4, 13.5, 52.6), start="2025-07-01", end="2025-07-02", sensors=("sentinel3",))
    result = AnalysisWorkflow(request).run({"sentinel3": cube})
    for dataset in (result.cube, result.thermal_cube):
        assert dataset.lst.attrs["crs"] == "EPSG:32633"
    assert heat_hazard_metrics(result.thermal_cube).lst_max.attrs["crs"] == "EPSG:32633"
    assert "crs" not in cube.lst.attrs  # the caller's dataset is left alone


def test_failed_swap_keeps_the_previous_store(tmp_path, monkeypatch):
    from pathlib import Path

    pytest.importorskip("zarr")
    store = tmp_path / "cube.zarr"
    write_zarr(xr.Dataset({"lst": ("x", [1.0, 2.0])}), store)
    replace = Path.replace

    def failing(self, target):
        if self.name.endswith(".writing"):
            raise OSError("disk error")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", failing)
    with pytest.raises(OSError, match="disk error"):
        write_zarr(xr.Dataset({"lst": ("x", [3.0, 4.0])}), store)
    monkeypatch.undo()
    assert open_zarr(store).lst.values.tolist() == [1.0, 2.0]
    assert [path.name for path in tmp_path.iterdir()] == ["cube.zarr"]


def test_era5_opens_the_zip_cds_returns_for_instant_and_accumulated_variables(tmp_path):
    import zipfile

    from citycube.providers import ERA5Provider

    times = np.arange("2025-08-01T00", "2025-08-01T03", dtype="datetime64[h]").astype("datetime64[ns]")
    coords = {"valid_time": times, "latitude": [52.6, 52.5], "longitude": [13.3, 13.4, 13.5], "number": 0}
    archive = tmp_path / "era5-abc.nc"
    with zipfile.ZipFile(archive, "w") as handle:
        for step, name, value, version in (("instant", "t2m", 290.0, "0001"), ("accum", "tp", 0.001, "0005")):
            part = tmp_path / f"{step}.nc"
            xr.Dataset(
                {name: (("valid_time", "latitude", "longitude"), np.full((3, 2, 3), value))},
                coords={**coords, "expver": ("valid_time", [version] * 3)},
            ).to_netcdf(part)
            handle.write(part, f"data_stream-oper_stepType-{step}.nc")
    result = ERA5Provider().open(archive)
    assert set(result.data_vars) == {"air_temperature_2m", "total_precipitation"}
    assert dict(result.sizes) == {"time": 3, "y": 2, "x": 3}
    assert float(result.air_temperature_2m.mean()) == 290.0
    assert result.total_precipitation.attrs["units"] == "m"
    assert result.attrs["crs"] == "EPSG:4326"


def test_sentinel1_reader_takes_band_names_and_nodata_from_snap_metadata(tmp_path):
    import struct

    from citycube import Sentinel1ReadConfig, read_s1_grd

    # What SNAP writes: VH first, no band descriptions, DIMAP XML in tag 65000.
    xml = b"<Dimap_Document>" + b"".join(
        b"<Spectral_Band_Info><BAND_INDEX>%d</BAND_INDEX><BAND_NAME>Sigma0_%s</BAND_NAME>"
        b"<NO_DATA_VALUE_USED>true</NO_DATA_VALUE_USED><NO_DATA_VALUE>0.0</NO_DATA_VALUE></Spectral_Band_Info>" % band
        for band in ((0, b"VH"), (1, b"VV"))
    ) + b"</Dimap_Document>\0"
    pixels = struct.pack("<4f", 0.0, 0.01, 0.0, 0.2)  # one row of two cells per band
    scale, tiepoint = struct.pack("<3d", 0.1, 0.1, 0.0), struct.pack("<6d", 0, 0, 0, 13.0, 52.0, 0)
    keys = struct.pack("<16H", 1, 1, 0, 3, 1024, 0, 1, 2, 1025, 0, 1, 1, 2048, 0, 1, 4326)
    blocks, offset = {}, 8
    for name, data in (("pixels", pixels), ("strips", struct.pack("<2I", 8, 16)), ("counts", struct.pack("<2I", 8, 8)),
                       ("scale", scale), ("tiepoint", tiepoint), ("keys", keys), ("xml", xml)):
        blocks[name] = offset
        offset += len(data)
    body = pixels + struct.pack("<2I", 8, 16) + struct.pack("<2I", 8, 8) + scale + tiepoint + keys + xml
    entries = [(256, 4, 1, 2), (257, 4, 1, 1), (258, 3, 2, 32 | 32 << 16), (259, 3, 1, 1), (262, 3, 1, 1), (273, 4, 2, blocks["strips"]),
               (277, 3, 1, 2), (278, 4, 1, 1), (279, 4, 2, blocks["counts"]), (284, 3, 1, 2), (339, 3, 2, 3 | 3 << 16),
               (33550, 12, 3, blocks["scale"]), (33922, 12, 6, blocks["tiepoint"]), (34735, 3, 16, blocks["keys"]), (65000, 2, len(xml), blocks["xml"])]
    path = tmp_path / "scene.tif"
    path.write_bytes(b"II*\0" + struct.pack("<I", offset) + body + struct.pack("<H", len(entries)) + b"".join(struct.pack("<HHII", *entry) for entry in entries) + bytes(4))

    scene = read_s1_grd(path, config=Sentinel1ReadConfig(observation_time="2025-08-11"))
    np.testing.assert_allclose(scene.sigma0_VH.values.ravel(), [np.nan, 0.01])
    np.testing.assert_allclose(scene.sigma0_VV.values.ravel(), [np.nan, 0.2])
    assert scene.valid_mask.values.ravel().tolist() == [False, True]


def test_sentinel1_reader_reads_only_the_area_asked_for(tmp_path):
    rasterio = pytest.importorskip("rasterio")
    from rasterio.transform import from_origin

    from citycube import AOI, Sentinel1ReadConfig, read_s1_grd

    path = tmp_path / "scene.tif"
    values = np.random.default_rng(0).uniform(0.01, 0.3, (2, 200, 300)).astype(np.float32)
    with rasterio.open(path, "w", driver="GTiff", width=300, height=200, count=2, dtype="float32", crs="EPSG:4326",
                       transform=from_origin(13.0, 53.0, 0.001, 0.001)) as target:
        target.write(values)
        target.descriptions = ("Sigma0_VV", "Sigma0_VH")
    config = Sentinel1ReadConfig(observation_time="2025-08-11")
    whole = read_s1_grd(path, config=config)
    part = read_s1_grd(path, config=config, aoi=AOI(west=13.1, south=52.9, east=13.15, north=52.95))
    assert part.sizes["x"] <= 62 and part.sizes["y"] <= 62  # 50 cells, 5 of margin per side, rounding
    assert part.x.min() < 13.1 and part.x.max() > 13.15 and part.y.min() < 52.9 and part.y.max() > 52.95
    xr.testing.assert_allclose(part, whole.sel(x=part.x, y=part.y, method="nearest"))
    with pytest.raises(ValueError, match="does not cover"):
        read_s1_grd(path, config=config, aoi=AOI(west=20.0, south=40.0, east=20.1, north=40.1))
