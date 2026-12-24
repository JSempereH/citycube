# Improvement review, December 2026

A short review (a handful of web searches and measurements on one machine),
not a systematic one. Downscaling literature is covered in more depth in
[`downscaling-review-2026.md`](downscaling-review-2026.md).

## Conclusion

The largest gain is not another downscaling algorithm but going from land
surface temperature to heat exposure. For speed, the cost is waiting on the
network in series, not computation.

## What related tools do that citycube does not

No established library doing the same job turned up; the searches found
mostly single-study repositories. Ideas worth taking from neighbouring work:

| Idea | Source | Value | Effort |
|---|---|---|---|
| Air temperature at 100 m from stations and satellite data | Netatmo studies ([Sydney](https://journals.plos.org/climate/article?id=10.1371%2Fjournal.pclm.0001050)); UrbClim emulator ([EGU 2026 abstract](https://meetingorganizer.copernicus.org/EGU26/EGU26-13797.html)) | Very high | High |
| Thermal comfort (UTCI, shade from buildings and trees) | [SOLWEIG](https://pypi.org/project/solweig/) / UMEP, as an optional integration | High | High |
| Heat by land use (ESA WorldCover) | [urban-heat-lst](https://github.com/senasarac00/urban-heat-lst) | High | Low |
| Exposed population and a vulnerability ranking of districts | own proposal | High | Medium |
| Sentinel-2 bands as predictors, not only indices | Sen-ET ([HESS 2026](https://hess.copernicus.org/articles/30/5593/2026/)) | To be measured | Low |

[Zhan et al. 2025](https://arxiv.org/abs/2509.16568) argue that satellite land
surface temperature is a poor surrogate for the heat people experience,
especially by day (only the abstract was read). Maps and district rankings
should say so.

[pyDMS](https://github.com/radosuav/pyDMS) is the reference implementation of
the method `local_trees` follows. It is GPL and citycube is EUPL: take ideas,
not code.

## State of the art

The October review still holds: one model per scene, ATPK residual correction,
no deep learning yet. Nothing seen here changes that. What is missing is
validation over more cities and seasons, and calibrated intervals.

## Efficiency, as measured

Few scenes, one city, one network connection: indications, not benchmarks.

| Measurement | Result |
|---|---|
| Sentinel-2 bands at 100 m, serial against parallel, three scenes | 2 to 2.7 times faster (**done**) |
| GDAL HTTP options (no directory listing, merged ranges, HTTP/2), one scene | 3.8 s to 3.6 s: not worth it |
| Rerun with everything downloaded | 9.3 s, of which 3.4 s reading from the network |
| ATPK and leaf regressions in that rerun | fractions of a second: no case for numba or a GPU |

A first run is documented at 13 to 21 minutes, mostly downloading.

Catalogue searches are now cached: the same rerun takes about 5.7 s instead of
9.3 s (the Sentinel-3 search alone was 6.2 s when timed on its own).

Not yet tried: `max_workers=4` by default for downloads, watching memory; query
sensors concurrently; read Sentinel-3 subsets from
[EOPF Zarr](https://zarr.eopf.copernicus.eu/data-and-tools/) once it is
confirmed as a stable service.

## Proposed order

1. Days: parallel bands, catalogue cache, a note on what surface temperature
   measures (all done).
2. One or two weeks: statistics by land use; predictor experiment validated
   against Landsat.
3. Then: validation over several cities and calibrated intervals.
4. Large project: air temperature, after checking that the target cities have
   enough stations and that their terms of use allow it.

## Done since

Land-cover statistics; the predictor experiment (bands made no difference);
multi-city validation and per-scene intervals. Numbers in
[`downscaling-research.md`](downscaling-research.md).
