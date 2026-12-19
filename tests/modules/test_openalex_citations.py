"""OpenAlex calls behind the weekly citation alert: a researcher's works with
their counts, and the works citing one of them. Both page, both refuse to
hand back a partial list."""

from __future__ import annotations

import pytest
import requests

from app.modules.scrape.ratelimit import SourceThrottledError
from app.modules.scrape.sources import openalex_source as oa


class _Resp:
    def __init__(self, payload=None, status_code=200):
        self._payload = payload if payload is not None else {}
        self.status_code = status_code

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"status {self.status_code}")


class _FakeSession:
    """Serves one response per call, in order; records the params."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(dict(params or {}))
        return self.responses.pop(0)


@pytest.fixture(autouse=True)
def no_throttle(monkeypatch):
    monkeypatch.setattr(oa, "openalex_slot", lambda: True)


def _install(monkeypatch, responses):
    fake = _FakeSession(responses)
    monkeypatch.setattr(oa, "_session", fake)
    return fake


def _works(n, start=0):
    return [
        {"id": f"https://openalex.org/W{start + i}", "title": f"T{start + i}", "cited_by_count": i}
        for i in range(n)
    ]


def _page(items, next_cursor=None):
    return _Resp({"results": items, "meta": {"next_cursor": next_cursor}})


def test_counts_follow_cursor_until_exhausted(monkeypatch):
    fake = _install(
        monkeypatch,
        [_page(_works(200), "c2"), _page(_works(3, start=200), None)],
    )
    out = oa.author_work_counts("A1")
    assert len(out) == 203
    # Cursor paging, not page numbers: OpenAlex keeps a cursor walk
    # consistent, while page= over a tied sort can skip or repeat items.
    assert [c["cursor"] for c in fake.calls] == ["*", "c2"]
    assert all("page" not in c for c in fake.calls)
    assert fake.calls[0]["filter"] == "author.id:A1"
    assert fake.calls[0]["per-page"] == 200
    assert out[0] == {"id": "W0", "title": "T0", "cited_by_count": 0}


def test_counts_stop_at_ten_pages(monkeypatch):
    fake = _install(monkeypatch, [_page(_works(200, start=i * 200), f"c{i}") for i in range(12)])
    out = oa.author_work_counts("A1")
    assert len(fake.calls) == 10
    assert len(out) == 2000


def test_citing_works_drop_repeated_ids(monkeypatch):
    item = {"id": "https://openalex.org/W9", "title": "Citing", "authorships": []}
    first = _works(199, start=1000) + [item]
    _install(monkeypatch, [_page(first, "c2"), _page([item], None)])
    ids = [c["id"] for c in oa.citing_works("W7")]
    assert len(ids) == 200
    assert ids.count("W9") == 1


def test_counts_treat_missing_count_as_zero(monkeypatch):
    _install(
        monkeypatch,
        [
            _Resp(
                {
                    "results": [
                        {"id": "https://openalex.org/W5", "title": "T", "cited_by_count": None}
                    ]
                }
            )
        ],
    )
    assert oa.author_work_counts("A1") == [{"id": "W5", "title": "T", "cited_by_count": 0}]


def test_citing_works_shapes_items(monkeypatch):
    fake = _install(
        monkeypatch,
        [
            _Resp(
                {
                    "results": [
                        {
                            "id": "https://openalex.org/W9",
                            "title": "Citing",
                            "publication_year": 2026,
                            "authorships": [
                                {
                                    "author": {
                                        "id": "https://openalex.org/A1",
                                        "display_name": "Ada Lovelace",
                                    }
                                },
                                {"author": {"id": "https://openalex.org/A2"}},
                            ],
                        }
                    ]
                }
            )
        ],
    )
    out = oa.citing_works("W7")
    assert out == [
        {
            "id": "W9",
            "title": "Citing",
            "year": 2026,
            "first_author": "Ada Lovelace",
            "author_ids": ["A1", "A2"],
        }
    ]
    params = fake.calls[0]
    assert params["filter"] == "cites:W7"
    assert params["sort"] == "publication_date:desc"
    assert "authorships" in params["select"]


def test_citing_works_page_failure_raises(monkeypatch):
    _install(monkeypatch, [_page(_works(200), "c2"), _Resp(status_code=500)])
    with pytest.raises(requests.HTTPError):
        oa.citing_works("W7")


def test_throttled_raises(monkeypatch):
    fake = _install(monkeypatch, [])
    monkeypatch.setattr(oa, "openalex_slot", lambda: False)
    with pytest.raises(SourceThrottledError):
        oa.author_work_counts("A1")
    with pytest.raises(SourceThrottledError):
        oa.citing_works("W7")
    assert fake.calls == []


def test_invalid_ids_make_no_request(monkeypatch):
    fake = _install(monkeypatch, [])
    assert oa.author_work_counts("X1") == []
    assert oa.citing_works("") == []
    assert oa.citing_works("A1") == []
    assert fake.calls == []
