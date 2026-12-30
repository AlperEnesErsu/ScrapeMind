"""`openalex_source.author_metrics`: one batched `/authors` request for the
researcher comparison page, so every row is measured at the same moment."""

from __future__ import annotations

import pytest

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
            import requests

            raise requests.HTTPError(f"status {self.status_code}")


class _FakeSession:
    """Answers every call with the authors whose ids were asked for."""

    def __init__(self, known: dict[str, dict] | None = None):
        self.known = known or {}
        self.calls: list[dict] = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(dict(params or {}))
        ids = (params or {}).get("filter", "").removeprefix("openalex:").split("|")
        results = [self.known[i] for i in ids if i in self.known]
        return _Resp({"results": results, "meta": {}})


def _author(aid, **extra):
    item = {"id": f"https://openalex.org/{aid}", "display_name": aid}
    item.update(extra)
    return item


@pytest.fixture(autouse=True)
def no_throttle(monkeypatch):
    monkeypatch.setattr(oa, "openalex_slot", lambda: True)


def _install(monkeypatch, known=None):
    fake = _FakeSession(known)
    monkeypatch.setattr(oa, "_session", fake)
    return fake


def test_one_request_for_many_ids(monkeypatch):
    fake = _install(monkeypatch, {a: _author(a) for a in ("A1", "A2", "A3")})
    oa.author_metrics(["A1", "A2", "A3"])
    assert len(fake.calls) == 1
    params = fake.calls[0]
    assert params["filter"] == "openalex:A1|A2|A3"
    assert params["per_page"] == 100
    assert "summary_stats" in params["select"]
    assert "counts_by_year" in params["select"]


def test_maps_fields(monkeypatch):
    _install(
        monkeypatch,
        {
            "A1": _author(
                "A1",
                display_name="X",
                works_count=5,
                cited_by_count=40,
                summary_stats={"h_index": 3, "i10_index": 2},
                counts_by_year=[
                    {"year": 2025, "cited_by_count": 9},
                    {"year": 2026, "cited_by_count": 4},
                ],
            )
        },
    )
    result = oa.author_metrics(["A1"])
    assert result["A1"] == {
        "name": "X",
        "works_count": 5,
        "cited_by_count": 40,
        "h_index": 3,
        "i10_index": 2,
        "by_year": {"2025": 9, "2026": 4},
    }


def test_missing_summary_stats_is_none(monkeypatch):
    _install(monkeypatch, {"A1": _author("A1", works_count=1, cited_by_count=0)})
    result = oa.author_metrics(["A1"])
    assert result["A1"]["h_index"] is None
    assert result["A1"]["i10_index"] is None
    assert result["A1"]["by_year"] == {}


def test_chunks_over_100(monkeypatch):
    ids = [f"A{i}" for i in range(150)]
    fake = _install(monkeypatch, {a: _author(a) for a in ids})
    result = oa.author_metrics(ids)
    assert [len(c["filter"].removeprefix("openalex:").split("|")) for c in fake.calls] == [100, 50]
    assert len(result) == 150


def test_missing_id_absent(monkeypatch):
    _install(monkeypatch, {"A1": _author("A1")})
    assert set(oa.author_metrics(["A1", "A2"])) == {"A1"}


def test_throttled_raises(monkeypatch):
    fake = _install(monkeypatch, {"A1": _author("A1")})
    monkeypatch.setattr(oa, "openalex_slot", lambda: False)
    with pytest.raises(SourceThrottledError):
        oa.author_metrics(["A1"])
    assert fake.calls == []


def test_empty_input_no_request(monkeypatch):
    fake = _install(monkeypatch)
    assert oa.author_metrics([]) == {}
    assert fake.calls == []
