# Changelog

All notable changes to `citycube` and the `worker/` service.
Detailed evidence for each change (real runs, bugs found) is in
`dev/history.md`; current limitations are in `docs/limitations.md` and `dev/roadmap.md`.

## Unreleased

### Added
- `DownscaleSpec(intervals=True)`: 90 % prediction intervals per scene, checked
  against Landsat over eight city-months (90 % mean coverage, about +/-4.8 K).
- `scripts/validate_multicity_landsat.py`: models, predictor sets and interval
  coverage against Landsat in several cities.
- `load_land_cover` (ESA WorldCover 2020/2021) and `land_cover_statistics`:
  temperature or any other grid summarised by type of surface.

### Fixed
- `max_products_per_sensor` no longer keeps some tiles of a Sentinel-2 pass and
  drops the rest, which left dates covering as little as 8 % of the area. Tiles
  that add nothing to the area are not downloaded, and passes are kept whole.
- Sentinel-2 clouds, shadows and snow (SCL) are blanked before indices are
  averaged, fused and used for downscaling; they went in as if they were ground.
  Maps now have gaps where the matched Sentinel-2 scene was cloudy. Masks are
  aggregated by majority and `SCL` classes are no longer averaged. With this and
  the tile fix the eight-city check was repeated: 2.92 K against 2.96 K for the
  repeated 1 km map (it was 3.04 against 3.11 K, partly on cut Sentinel-2 dates).
- OpenAQ interpolation: one silent station turned the whole map into NaN while
  marked valid, and stations beyond `max_distance_m` still weighed in.
- `s2_composite_method` works in `execute()`; it always failed on the metadata
  check. The composite serves every scene of the period.
- Sentinel-1 through SNAP (the default backend) had VV and VH swapped, and with
  them `VH_VV_ratio_dB` and `RVI`; zeros outside the scene counted as measured
  backscatter. Band names and the no-data value now come from SNAP's own
  metadata. Results made with `sentinel1_backend="snap"` should be recomputed.
- Sentinel-1 through SNAP reads only the requested area of the processed scene
  (`read_s1_grd(aoi=...)`); reading all of it for one city took over 10 GB.
- ERA5 opens the zip that CDS returns when instantaneous and accumulated
  variables (temperature and precipitation) are requested together.
- `scripts/canary.py --full` no longer fails when every recent Sentinel-2 scene is
  too cloudy; it skips the downscaling check and says so.
- OpenAQ `max_locations` counts only stations that measure the requested
  variables (others took their places), and is part of the cache key.
- Progress is reported after each product, not once per sensor at the end.
- The downscaled result opens without Dask, so reductions over all its axes
  (`.median()`) no longer raise `NotImplementedError`.
- Writing a cube over the Zarr store or NetCDF file it was read from destroyed
  it (`result.save` into the `execute` directory). The new copy is now written
  beside the old one and swapped in; a failed write keeps the old one.
- `DownscaleSpec.from_dict` defaulted to `random_forest`, not to the class
  default `local_trees` (JSON requests without a `model`).
- `local_trees`, `random_forest` and `xgboost` no longer crash when the fine
  acquisition does not reach a window or a whole scene; a scene with no fine
  cell is skipped and listed.
- OpenAQ: ppm and ppb are converted to ug/m3 (25 degC, 1013 hPa) instead of
  being mixed with it, -999 codes are missing values, and measurements in units
  that cannot be converted are left out with a warning.
- ERA5 and CAMS cubes are cut to the requested period (CDS also returns other
  days of the same months).
- Regridding a fine projected source onto a geographic grid averages it
  instead of subsampling it.
- Maps of a result carry their CRS, so `write_cog` works on them directly.
- The getting-started guide reused `result` for the Landsat example, which
  broke the two examples after it.
- `estimate_request` counts the interval variables; concurrent runs no longer
  share one catalogue-cache temporary file.

### Performance
- Sentinel-2 COG bands are read in parallel, one thread per band: three Berlin scenes at
  100 m read 2 to 2.7 times faster (3.8 to 1.4 s, 9 to 4 s), with identical pixel sums.
- `execute()` keeps catalogue searches under `<output>/catalog/` for 24 hours
  (`catalog_cache_hours`); periods that ended in the last week are always searched.

### Changed (breaking)
- The package is renamed from `sentinel_analysis` to `citycube`
  (`pip install citycube`, `import citycube as cc`, command line `citycube`).
  The build-time commit variable is now `CITYCUBE_GIT_COMMIT`. It covers more
  than Sentinel missions (Landsat, ECOSTRESS, ERA5, CAMS, OpenAQ, terrain), and
  its core is the city or polygon cube.
- `AnalysisResult.predictor_cube` is replaced by `AnalysisResult.predictors`, one
  fine-resolution cube per sensor on its own acquisition times
  (`predictors/<sensor>.zarr` on disk). The merged cube outer-joined every sensor's
  times and was mostly NaN fill; a Berlin run's peak memory fell from over 6 GB to 0.8 GB.
- `downscale_per_scene(cube, fine_predictors, ...)` takes one sensor's cube
  (`result.predictors["sentinel2"]`) and static terrain from `terrain=`.
- Per-scene downscaling defaults to `correction="atpk"` (area-to-point kriging of the
  coarse residual: no coarse-cell steps, exact conservation) and `mask_unobserved=True`
  (no clear-sky values presented under clouds).
- `shapely>=2.0` is a core dependency.

### Added
- `correction="atpk"`: area-to-point kriging of the coarse residual (the residual step of
  ATPRK), with a point covariance deconvolved per scene and simple kriging. Exact
  conservation without coarse-cell steps; for Landsat it was the best correction at every
  scale, for Sentinel-3 its accuracy is within 0.03 K of `smooth` (`dev/downscaling-review-2026.md`).
- `sharpen_landsat`: Landsat land surface temperature from its native ~100 m to 30 m with
  Sentinel-2; 13-20 % lower error than interpolation in a degradation test at 180-270 m.
- Landsat tiles of one pass (adjacent WRS rows) are mosaicked into one map instead of
  appearing as two acquisitions seconds apart.
- Sentinel-2 and Landsat COG reads are stored as AOI subsets keyed by grid: a rerun reads
  nothing remotely (Berlin: Sentinel-2 from about 10 minutes to under a second).
- Sentinel-2 tiles are mosaicked per date as they arrive, so memory holds one map per date
  rather than every tile (Landsat at 30 m: peak 1.9 GB to 1.45 GB).
- Cloud probe results are stored per AOI, so rejected products are not probed again on a
  rerun (98 s to 2 ms).
- `local_trees` fits its leaf regressions in closed form instead of thousands of
  scikit-learn objects: identical results, about 3 times faster per scene.
- Remote COG reads time out on stalled connections (a single hung read had blocked a run
  for half an hour) and are retried.
- `scripts/measure_resources.py`: time, peak memory and disk of real runs; results in
  `docs/limitations.md`.
- `dev/downscaling-review-2026.md`: literature review of LST downscaling and the decisions
  it led to.
- `model="local_trees"`: a pyDMS-style downscaler, a global model plus local models in
  moving windows of coarse cells, bagged trees with linear leaves, blended by residual.
  It is now the default model: on Berlin it had the lowest blocked-holdout error and beat
  the repeated 1 km map against Landsat, where the Random Forest did worst.
- Workflow downscaling streams each scene to `downscaled.zarr`, so memory holds one scene.
- Product selection by AOI coverage computed from catalogue footprints
  (`min_aoi_coverage`, default 0.3), with tiles of one pass counted together.
- Sentinel-3 clear-sky probe (`min_clear_fraction`): ~14 MB per candidate measures the
  share of the AOI that is clear and within the 45 degree view-angle cut, before the LST
  is downloaded; cached subsets are judged from their own data; rejects are in
  `provenance["probed_out"]`.
- Polygon AOIs: `AOI.from_geojson`, `AOI.from_geometry`, `AOI.from_dict`/`to_dict`;
  the polygon drives coverage, the cloud probe and masks the downscaled output.
  The worker accepts `aoi.geometry` and its map sends non-rectangular drawings.
- Zonal statistics: `ZoneSet.from_geojson`, `zonal_statistics`, `ZoneSet.to_geojson`,
  plus `aoi_mask` and `clip_to_aoi`.

## 0.2.0 - 2026-10-08

### Added
- Per-scene LST downscaling as a workflow stage: `AnalysisRequest(downscale=DownscaleSpec(...))`
  and `downscale_per_scene`, the protocol the multi-city benchmark found most accurate.
- `thermal_overpass="day"|"night"` filters Sentinel-3 and ECOSTRESS passes before ranking.
- `on_product_error="skip"` (default): a product that fails to download or read is left
  out and listed in `provenance["failed_products"]` instead of aborting the run.
- Request size estimate and limits (`estimate_request`, `RequestLimits`); `execute()`
  rejects oversized requests before downloading; `citycube plan` shows the estimate.
- `check_credentials()` / `citycube check-credentials`: live authentication
  against CDSE, Earthdata (with token expiry), CDS, ADS and OpenAQ.
- `scripts/canary.py` (`make canary`): daily smallest real end-to-end run for cron.
- Every result's provenance records the package version and git commit (`build_info()`).
- Worker: jobs run in isolated child processes with cancellation (`POST /jobs/{id}/cancel`),
  a timeout, out-of-memory containment and a per-job log (`GET /jobs/{id}/log`);
  `DELETE /jobs/{id}`; retention of finished jobs; free-disk guard (HTTP 507);
  `GET /health/ready`; per-job metrics; JSON logs; request size limits (HTTP 422).
- Worker UI: cancel, delete, log viewer, metrics, readiness report, and the new
  request options (daytime passes, terrain, downscaling).
- Container: pinned dependencies (`worker/requirements.lock`), unprivileged user,
  `HEALTHCHECK`, restart policy, memory cap, init process, commit baked in.
- CI: frontend lint and build; worker tests installed from the lock.

### Fixed (found by running the guide notebooks on real data)
- The predictor cube outer-joined hourly ERA5 times onto every sensor variable:
  a 3-week Berlin run needed over 6 GB for a 0.1 GB request (now 0.8 GB). Auxiliary
  sources stay in the fused cube and `result.auxiliary`, regridded to the thermal grid.
- Datetime variables with gaps (`*_matched_time`) were written to Zarr and NetCDF but
  could not be read back; times are now encoded exactly to the microsecond.
- `grid_s5p` binned each TROPOMI pixel into the one 0.01 degree cell holding its centre,
  leaving most of the grid empty; pixels now fill their footprint (`footprint_radius_km`).
- Sentinel-1 indices lacked the metadata contract, so any fusion with Sentinel-1 failed.
- The CAMS forecast request asked for 24 hours x 41 lead times per day; forecasts now
  read as one valid-time axis (`forecast_to_time`), and a reanalysis request for recent
  dates fails with a hint to use the forecast dataset.
- Auxiliary sources are acquired before satellite products, so their errors surface at once.
- ERA5-Land requests for variables it does not have fail before queueing.
- Regridding failed when a small AOI fell inside a single row or column of a coarse
  source (one 0.25 degree ERA5 row over a city).
- `collocate_stations` required satellite and station times to be identical, which they
  never are; it now pairs the nearest observation within a tolerance and reports stations
  outside the cube or without matches instead of failing.
- Products without cloud cover (Sentinel-1, Sentinel-5P) were truncated to the first days
  of the period; they are now sampled evenly through it. Sentinel-5P skips night-side orbits.
- Invalid AOIs (inverted, out of range, non-numeric) are rejected on creation; an inverted
  AOI used to reach the worker as an HTTP 500. `sensors` given as a string is rejected.

- `execute(max_workers>1)` (the worker's default of 4) could segfault: HDF5 is not thread
  safe, and Sentinel-3/5P reads and AOI-subset writes ran concurrently. All threaded
  NetCDF I/O now holds `storage.NETCDF_LOCK`; downloads stay parallel.

### Security
- Worker job logs no longer record the CDSE OAuth client id, which `openeo` logs at INFO.
- Concurrent downloads of one job result no longer share (and delete) one temporary zip.
- Frontend: `maplibre-gl` 5 to 6.13 (critical XSS advisory in its HTML sanitizer).
- Replaced deprecated `rasterio` and `xarray` calls before they become errors.

### Added (continued)
- `write_netcdf` / `netcdf_safe`: NetCDF output of cubes with provenance attributes.
- Downscaling: `correction="smooth"` (default in `DownscaleSpec`) removes 1 km steps from
  the coarse correction; `mask_unobserved=True` leaves cloud-covered cells empty instead of
  showing clear-sky predictions; downscaled variables carry units.
- Guide notebooks rebuilt as a numbered series (01 to 07) executed on real data.

### Changed
- `docs/roadmap.md` now holds the current state; the chronological log moved to
  `docs/history.md`.
- `sentinel1_backend="hyp3_rtc"` and `"s1ard"` emit a `UserWarning` (experimental).
- `CoarseConsistentDownscaler` keeps the base model's `downscaled_extrapolation` flag.

## 0.1.0

Initial multisensor workflow, downscaling toolkit and worker; see `docs/history.md`.
