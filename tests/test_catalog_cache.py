from __future__ import annotations

from datetime import date
import os
import time

from citycube import AOI, AnalysisRequest, ProductRef
from citycube.workflow.catalog_cache import cached_search


def _request(end: str = "2025-06-20", **kwargs) -> AnalysisRequest:
    return AnalysisRequest(aoi=AOI(13.2, 52.4, 13.5, 52.6), start="2025-06-01", end=end, **kwargs)


class _Search:
    def __init__(self, products=None):
        self.calls = 0
        self.products = [ProductRef("1", "one", "T", "2025-06-10T10:00:00Z", None, None, True, "", {"attributes": {"cloudCover": 3.0}})] if products is None else products

    def __call__(self):
        self.calls += 1
        return self.products


def test_a_repeated_search_is_read_from_disk(tmp_path):
    search = _Search()
    first = cached_search(tmp_path, "sentinel3", _request(), 10, search)
    second = cached_search(tmp_path, "sentinel3", _request(), 10, search)

    assert search.calls == 1
    assert second == first


def test_a_different_query_an_old_entry_or_zero_age_searches_again(tmp_path):
    search = _Search()
    cached_search(tmp_path, "sentinel3", _request(), 10, search)
    cached_search(tmp_path, "sentinel3", _request(end="2025-06-21"), 10, search)
    cached_search(tmp_path, "sentinel3", _request(), 11, search)
    assert search.calls == 3

    two_days_ago = time.time() - 48 * 3600
    for path in tmp_path.iterdir():
        os.utime(path, (two_days_ago, two_days_ago))
    cached_search(tmp_path, "sentinel3", _request(), 10, search)
    cached_search(tmp_path, "sentinel3", _request(), 10, search, max_age_hours=0)
    assert search.calls == 5


def test_recent_periods_and_empty_results_are_not_kept(tmp_path):
    recent = _Search()
    for _ in range(2):
        cached_search(tmp_path, "sentinel3", _request(end=date.today().isoformat()), 10, recent)
    empty = _Search(products=[])
    for _ in range(2):
        cached_search(tmp_path, "sentinel3", _request(), 10, empty)

    assert recent.calls == 2
    assert empty.calls == 2
    assert list(tmp_path.iterdir()) == []


def test_an_unreadable_entry_is_replaced(tmp_path):
    search = _Search()
    cached_search(tmp_path, "sentinel3", _request(), 10, search)
    next(tmp_path.iterdir()).write_text("not json")

    assert cached_search(tmp_path, "sentinel3", _request(), 10, search) == search.products
    assert cached_search(tmp_path, "sentinel3", _request(), 10, search) == search.products
    assert search.calls == 2
