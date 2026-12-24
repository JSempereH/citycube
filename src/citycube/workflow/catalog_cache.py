"""Catalogue search results kept on disk between runs of the same request.

A rerun with every product already downloaded still spent most of its time
searching the catalogues (6 s of 9 s for three weeks of Sentinel-3 over
Berlin). Results are reused for a limited time only, and never for a period
that can still receive new acquisitions.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import time
from typing import Callable
import uuid

from ..catalog import ProductRef
from .request import AnalysisRequest, _as_instant

DEFAULT_MAX_AGE_HOURS = 24.0
# Products reach the catalogues days after acquisition: a period ending more
# recently than this is always searched again.
SETTLING_TIME = timedelta(days=7)
# Bump when a search returns something different for the same request.
CACHE_VERSION = 1

logger = logging.getLogger(__name__)


def cached_search(
    directory: str | Path,
    sensor: str,
    request: AnalysisRequest,
    limit: int,
    search: Callable[[], list[ProductRef]],
    *,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
) -> list[ProductRef]:
    """``search()``, or its stored result if it is recent enough to reuse."""

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if max_age_hours <= 0 or _as_instant(request.end, end_of_day=True) > now - SETTLING_TIME:
        return search()
    # Everything an adapter's search depends on.
    query = {
        "version": CACHE_VERSION,
        "sensor": sensor,
        "aoi": request.aoi.to_dict(),
        "start": str(request.start),
        "end": str(request.end),
        "limit": limit,
        "variables": list(request.variables),
        "s2_cloud_cover_max": request.s2_cloud_cover_max,
        "sentinel1_backend": request.sentinel1_backend,
        "sentinel2_source": request.sentinel2_source,
        "cdse_catalog_url": os.getenv("CDSE_CATALOG_URL"),
    }
    key = hashlib.sha1(json.dumps(query, sort_keys=True).encode(), usedforsecurity=False).hexdigest()[:16]
    path = Path(directory) / f"{sensor}__{key}.json"
    try:
        if time.time() - path.stat().st_mtime < max_age_hours * 3600:
            products = [ProductRef(**item) for item in json.loads(path.read_text(encoding="utf-8"))]
            logger.info("%s: reusing the catalogue search stored in %s", sensor, path)
            return products
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError) as exc:
        logger.warning("Ignoring unreadable catalogue cache %s: %s", path, exc)
    products = search()
    # An empty answer is not kept: it may be a passing catalogue problem.
    if products:
        try:
            text = json.dumps([asdict(product) for product in products])
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(f"{path.name}.{uuid.uuid4().hex}.part")
            partial.write_text(text, encoding="utf-8")
            partial.replace(path)
        except (OSError, TypeError, ValueError) as exc:
            logger.warning("Could not store the %s catalogue search: %s", sensor, exc)
    return products
