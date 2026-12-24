"""Which predictors, and how wide must the intervals be? Several cities against Landsat.

For each case (a city and a month) this fetches daytime Sentinel-3,
Sentinel-2 and Landsat, then for each model and predictor set:

* compares the 100 m result with every same-morning Landsat scene (never used
  for training), against repeating the 1 km value: RMSE, correlation and the
  error after removing each map's mean;
* cross-validates each scene on two complementary checkerboards of 5 km
  blocks, so every 1 km cell gets an out-of-sample residual;
* calibrates a 90 % conformal half-width per scene from those residuals and
  measures its coverage: at 1 km on the other checkerboard, and at 100 m
  against Landsat, both as it is and after removing the scene's mean
  difference with Landsat (sensor, time and level).

One case per process, to keep memory flat; results go to
``output/multicity-landsat/<case>.json``. Run one live-data script at a time:

    uv run --extra optical --extra cloud --extra landsat --extra ml \\
      python scripts/validate_multicity_landsat.py berlin-aug
    uv run ... python scripts/validate_multicity_landsat.py --summary
"""

from __future__ import annotations

import dataclasses
import json
import logging
import sys
import time
from pathlib import Path

import numpy as np
import xarray as xr

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _liveguard import acquire  # noqa: E402
import citycube as cc  # noqa: E402

OUTPUT = PROJECT_ROOT / "output" / "multicity-landsat"
# name: (west, south, east, north, start, end)
CASES = {
    "berlin-aug": (13.20, 52.40, 13.55, 52.58, "2026-08-01", "2026-08-31"),
    "berlin-apr": (13.20, 52.40, 13.55, 52.58, "2026-04-01", "2026-04-30"),
    "madrid-jul": (-3.82, 40.34, -3.58, 40.52, "2026-07-01", "2026-07-31"),
    "athens-jul": (23.62, 37.90, 23.86, 38.08, "2026-07-01", "2026-07-31"),
    "warsaw-aug": (20.88, 52.14, 21.14, 52.32, "2026-08-01", "2026-08-31"),
    "guadalajara-apr": (-103.50, 20.57, -103.25, 20.77, "2026-04-01", "2026-04-30"),
    "mexico-city-mar": (-99.25, 19.30, -99.00, 19.52, "2026-03-01", "2026-03-31"),
    "nairobi-feb": (36.70, -1.40, 36.95, -1.20, "2026-02-01", "2026-02-28"),
}
TERRAIN = ("elevation", "slope", "cos_incidence")
INDICES = ("NDVI", "NDBI", "EVI", "NDMI")
BANDS = ("B02", "B03", "B04", "B08", "B11", "B12")
PREDICTOR_SETS = {"indices": INDICES + TERRAIN, "bands": BANDS + TERRAIN, "indices+bands": INDICES + BANDS + TERRAIN}
MODELS = ("linear", "local_trees")
BLOCK = 5
ALPHA = 0.1


def fetch(case: str):
    west, south, east, north, start, end = CASES[case]
    aoi = cc.AOI(west, south, east, north)
    fine = cc.AnalysisGrid.for_aoi(aoi, resolution_m=100)
    request = cc.AnalysisRequest(
        aoi=aoi, start=start, end=end, sensors=("sentinel3", "sentinel2", "landsat"), max_products_per_sensor=12,
        grid=fine, predictor_grid=fine, thermal_grid=cc.AnalysisGrid.for_aoi(aoi, resolution_m=1000, crs=fine.crs),
    )
    request = dataclasses.replace(
        request, sentinel2_source="stac_cog", s2_cloud_cover_max=60, thermal_overpass="day", terrain_predictors=True,
        min_clear_fraction=0.5, temporal_tolerances={"landsat": np.timedelta64(1, "D")},
    )
    return cc.AnalysisWorkflow(request).execute(OUTPUT / "work" / case, max_workers=1)


def landsat_pairs(result, downscaled):
    """(Sentinel-3 time, Landsat map) for every Landsat scene of the same morning."""

    landsat = result.predictors.get("landsat")
    if landsat is None:
        return []
    pairs = []
    for t_landsat in landsat.time.values:
        reference = landsat["landsat_lst"].sel(time=t_landsat)
        nearest = downscaled.time.values[np.argmin(np.abs(downscaled.time.values - t_landsat))]
        if float(reference.notnull().mean()) >= 0.3 and abs(nearest - t_landsat) <= np.timedelta64(3, "h"):
            pairs.append((nearest, reference))
    return pairs


def scores(estimate: np.ndarray, reference: np.ndarray) -> dict | None:
    both = np.isfinite(estimate) & np.isfinite(reference)
    if both.sum() < 500:
        return None
    e, r = estimate[both], reference[both]
    return {
        "pixels": int(both.sum()), "rmse": float(np.sqrt(np.mean((e - r) ** 2))), "correlation": float(np.corrcoef(e, r)[0, 1]),
        "pattern_rmse": float(np.sqrt(np.mean(((e - e.mean()) - (r - r.mean())) ** 2))),
    }


def cross_residuals(result, spec: dict) -> tuple[np.ndarray, np.ndarray]:
    """Out-of-sample 1 km residuals (time, y, x) and each cell's fold."""

    cube = result.cube
    rows, cols = np.indices((cube.sizes["y"], cube.sizes["x"]))
    fold = (rows // BLOCK + cols // BLOCK) % 2
    residuals = np.full(cube["lst"].shape, np.nan)
    observed = cube["lst"].assign_attrs(crs=cube.attrs["crs"])
    for held in (0, 1):
        hidden = xr.DataArray(fold == held, dims=("y", "x"), coords={"y": cube.y, "x": cube.x})
        training = cube.assign(lst=cube["lst"].where(~hidden))
        fine = cc.downscale_per_scene(training, result.predictors["sentinel2"], terrain=result.terrain, min_samples=20, mask_unobserved=False, **spec)
        aggregated = cc.reaggregate_to_target(fine["lst_downscaled"].assign_attrs(crs=cube.attrs["crs"]), observed)
        for index, timestamp in enumerate(cube.time.values):
            if timestamp in aggregated.time.values:
                difference = aggregated.sel(time=timestamp).values - cube["lst"].values[index]
                residuals[index][fold == held] = difference[fold == held]
    return residuals, fold


def half_width(residuals: np.ndarray) -> float:
    values = np.abs(residuals[np.isfinite(residuals)])
    if values.size < 30:
        return float("nan")
    level = min(1.0, np.ceil((values.size + 1) * (1 - ALPHA)) / values.size)
    return float(np.quantile(values, level, method="higher"))


def evaluate(result, spec: dict) -> dict:
    cube = result.cube
    downscaled = cc.downscale_per_scene(cube, result.predictors["sentinel2"], terrain=result.terrain, **spec)
    residuals, fold = cross_residuals(result, spec)
    finite = residuals[np.isfinite(residuals)]
    record: dict = {"holdout_rmse": float(np.sqrt(np.mean(finite**2))), "landsat": [], "coarse_coverage": []}
    for index in range(cube.sizes["time"]):
        for calibrate, test in ((0, 1), (1, 0)):
            width = half_width(residuals[index][fold == calibrate])
            values = residuals[index][fold == test]
            values = values[np.isfinite(values)]
            if np.isfinite(width) and values.size >= 30:
                record["coarse_coverage"].append({"coverage": float(np.mean(np.abs(values) <= width)), "cells": int(values.size), "half_width": width})
    for timestamp, reference in landsat_pairs(result, downscaled):
        estimate = downscaled["lst_downscaled"].sel(time=timestamp).values
        repeated = cube["lst"].sel(time=timestamp).reindex(y=reference.y, x=reference.x, method="nearest").values
        row = scores(estimate, reference.values)
        baseline = scores(np.where(np.isfinite(estimate), repeated, np.nan), reference.values)
        if row is None or baseline is None:
            continue
        index = int(np.flatnonzero(cube.time.values == timestamp)[0])
        width = half_width(residuals[index])
        both = np.isfinite(estimate) & np.isfinite(reference.values)
        difference = estimate[both] - reference.values[both]
        row.update({
            "time": str(timestamp)[:16], "repeated": baseline, "half_width": width,
            "fine_coverage": float(np.mean(np.abs(difference) <= width)),
            "fine_coverage_without_bias": float(np.mean(np.abs(difference - difference.mean()) <= width)),
            "bias": float(difference.mean()),
        })
        record["landsat"].append(row)
    return record


def run(case: str) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "openeo", "urllib3", "rasterio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    acquire("validate_multicity_landsat.py")
    started = time.time()
    result = fetch(case)
    report: dict = {"case": case, "scenes": int(result.cube.sizes["time"]), "failed": result.provenance.get("failed_products", []), "runs": {}}
    for model in MODELS:
        for name, predictors in PREDICTOR_SETS.items():
            spec = {"model": model, "correction": "atpk", "predictors": [p for p in predictors if p in result.cube]}
            logging.info("%s: %s with %s", case, model, name)
            try:
                report["runs"][f"{model}/{name}"] = evaluate(result, spec)
            except ValueError as exc:
                report["runs"][f"{model}/{name}"] = {"error": str(exc)}
    report["seconds"] = round(time.time() - started)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / f"{case}.json").write_text(json.dumps(report, indent=2))


def summary() -> None:
    reports = [json.loads(path.read_text()) for path in sorted(OUTPUT.glob("*.json"))]
    labels = [f"{model}/{name}" for model in MODELS for name in PREDICTOR_SETS]
    print("Holdout RMSE at 1 km (K)")
    for report in reports:
        cells = "  ".join(f"{label}={report['runs'].get(label, {}).get('holdout_rmse', float('nan')):.2f}" for label in labels)
        print(f"  {report['case']:17s} scenes={report['scenes']:2d}  {cells}")
    print("\nAgainst Landsat at 100 m, mean over scenes: rmse / pattern rmse (repeated 1 km)")
    for report in reports:
        for label in labels:
            rows = report["runs"].get(label, {}).get("landsat", [])
            if rows:
                print(f"  {report['case']:17s} {label:26s} n={len(rows)}  {np.mean([r['rmse'] for r in rows]):.2f}/{np.mean([r['pattern_rmse'] for r in rows]):.2f}"
                      f"  ({np.mean([r['repeated']['rmse'] for r in rows]):.2f}/{np.mean([r['repeated']['pattern_rmse'] for r in rows]):.2f})")
    print("\nCoverage of 90 % intervals: 1 km | 100 m Landsat | 100 m without bias (half-width K)")
    for label in labels:
        coarse = [c for report in reports for c in report["runs"].get(label, {}).get("coarse_coverage", [])]
        fine = [r for report in reports for r in report["runs"].get(label, {}).get("landsat", [])]
        if coarse and fine:
            total = sum(c["cells"] for c in coarse)
            print(f"  {label:26s} {sum(c['coverage'] * c['cells'] for c in coarse) / total:.2f} | {np.mean([r['fine_coverage'] for r in fine]):.2f}"
                  f" (range {min(r['fine_coverage'] for r in fine):.2f}-{max(r['fine_coverage'] for r in fine):.2f})"
                  f" | {np.mean([r['fine_coverage_without_bias'] for r in fine]):.2f}  ({np.median([r['half_width'] for r in fine]):.2f})")


if __name__ == "__main__":
    if sys.argv[1:] == ["--summary"]:
        summary()
    elif len(sys.argv) == 2 and sys.argv[1] in CASES:
        run(sys.argv[1])
    else:
        raise SystemExit(f"usage: validate_multicity_landsat.py <{'|'.join(CASES)}> | --summary")
