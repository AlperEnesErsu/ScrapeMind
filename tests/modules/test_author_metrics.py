"""`service.author_metrics.metrics_for`: the per-author Redis cache in front
of OpenAlex's batched metrics call, shared by the researcher card and the
comparison page."""

from __future__ import annotations

import pytest

from app.modules.scrape import ratelimit
from app.modules.scrape.service import author_metrics as am
from app.modules.scrape.sources import openalex_source


class _FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    def get(self, key):
        return self.store.get(key)

    def setex(self, key, ttl, value):
        self.store[key] = value


def _m(cited):
    return {
        "name": "X",
        "works_count": 1,
        "cited_by_count": cited,
        "h_index": 1,
        "i10_index": 0,
        "by_year": {"2026": 1},
    }


@pytest.fixture
def redis(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(ratelimit, "_client", lambda: fake)
    return fake


def _fetch(monkeypatch, known=None, error=None):
    calls: list[list[str]] = []

    def fake(ids):
        calls.append(list(ids))
        if error is not None:
            raise error
        return {i: (known or {})[i] for i in ids if i in (known or {})}

    monkeypatch.setattr(openalex_source, "author_metrics", fake)
    return calls


def test_cached_ids_are_not_fetched(redis, monkeypatch):
    calls = _fetch(monkeypatch, {"A1": _m(5)})
    first = am.metrics_for(["A1"])
    second = am.metrics_for(["A1"])
    assert len(calls) == 1
    assert first.found == second.found == {"A1": _m(5)}
    assert second.failed is False


def test_only_uncached_ids_fetched(redis, monkeypatch):
    calls = _fetch(monkeypatch, {"A1": _m(5), "A2": _m(7)})
    am.metrics_for(["A1"])
    batch = am.metrics_for(["A1", "A2", "A1"])
    assert calls[-1] == ["A2"]
    assert set(batch.found) == {"A1", "A2"}


def test_not_found_id_is_remembered(redis, monkeypatch):
    calls = _fetch(monkeypatch, {})
    batch = am.metrics_for(["A9"])
    assert batch.not_found == {"A9"}
    assert batch.failed is False
    again = am.metrics_for(["A9"])
    assert len(calls) == 1
    assert again.not_found == {"A9"}
    assert "author_metrics:miss:A9" in redis.store


def test_failure_returns_cache_and_flags(redis, monkeypatch):
    _fetch(monkeypatch, {"A1": _m(5)})
    am.metrics_for(["A1"])
    _fetch(monkeypatch, error=RuntimeError("openalex down"))
    batch = am.metrics_for(["A1", "A2"])
    assert batch.found == {"A1": _m(5)}
    assert batch.failed is True
    assert batch.not_found == set()
    assert "author_metrics:miss:A2" not in redis.store


def test_no_redis_still_works(monkeypatch):
    monkeypatch.setattr(ratelimit, "_client", lambda: None)
    calls = _fetch(monkeypatch, {"A1": _m(5)})
    assert am.metrics_for(["A1"]).found == {"A1": _m(5)}
    assert am.metrics_for(["A1"]).found == {"A1": _m(5)}
    assert len(calls) == 2


def test_empty_input_no_fetch(redis, monkeypatch):
    calls = _fetch(monkeypatch, {})
    batch = am.metrics_for([])
    assert calls == []
    assert batch.found == {} and batch.not_found == set() and batch.failed is False
