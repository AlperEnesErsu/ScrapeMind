"""Per-author OpenAlex metrics behind a Redis cache.

One cache for two readers: the dashboard "Yayınlarım" card
(`researcher.researcher_profile`) and the researcher comparison page
(`compare.build_comparison`). Sharing it is the point — two caches on two
24-hour clocks would let the same researcher see two different citation
totals on two pages (spec: `docs/superpowers/specs/2026-12-20-researcher-compare-design.md`).

Cached per author, not per request, so a comparison of 40 authors where 38
are already cached asks OpenAlex for two. An id OpenAlex answers for but does
not return (unknown, or merged into another author record) is remembered as
a miss for an hour, so it does not spend the shared budget on every view.
A failed call (throttle, HTTP error, network) remembers nothing: the next
view tries again. With no Redis there is no cache, only live calls.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import structlog

logger = structlog.get_logger(__name__)

CACHE_TTL = 24 * 3600
MISS_TTL = 3600


def _key(author_id: str) -> str:
    return f"author_metrics:{author_id}"


def _miss_key(author_id: str) -> str:
    return f"author_metrics:miss:{author_id}"


@dataclass
class MetricsBatch:
    """`found` maps id -> metrics dict (see `openalex_source.author_metrics`),
    `not_found` holds ids OpenAlex did not return, `failed` is True when the
    live call did not complete — ids neither found nor not_found are then
    simply unknown."""

    found: dict[str, dict] = field(default_factory=dict)
    not_found: set[str] = field(default_factory=set)
    failed: bool = False


def _client():
    from app.modules.scrape.ratelimit import _client as redis_client

    return redis_client()


def _get(client, key: str) -> str | None:
    if client is None:
        return None
    try:
        raw = client.get(key)
    except Exception:  # noqa: BLE001 — a cache miss, never an error
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return raw


def _put(client, key: str, ttl: int, value: str) -> None:
    if client is None:
        return
    try:
        client.setex(key, ttl, value)
    except Exception:  # noqa: BLE001
        pass


def metrics_for(ids: list[str]) -> MetricsBatch:
    """Metrics for `ids`: cached ones from Redis, the rest in one batched
    OpenAlex call (`openalex_source.author_metrics`, read at call time so
    tests can patch it)."""
    from app.modules.scrape.sources import openalex_source

    batch = MetricsBatch()
    client = _client()
    wanted: list[str] = []
    for author_id in dict.fromkeys(i for i in ids if i):
        raw = _get(client, _key(author_id))
        if raw:
            try:
                batch.found[author_id] = json.loads(raw)
                continue
            except ValueError:
                pass
        if _get(client, _miss_key(author_id)):
            batch.not_found.add(author_id)
            continue
        wanted.append(author_id)

    if not wanted:
        return batch

    try:
        fetched = openalex_source.author_metrics(wanted)
    except Exception:  # noqa: BLE001 — OpenAlex down/throttled is not our error
        logger.warning("author_metrics_fetch_failed", count=len(wanted))
        batch.failed = True
        return batch

    for author_id in wanted:
        metrics = fetched.get(author_id)
        if metrics is None:
            batch.not_found.add(author_id)
            _put(client, _miss_key(author_id), MISS_TTL, "1")
        else:
            batch.found[author_id] = metrics
            _put(client, _key(author_id), CACHE_TTL, json.dumps(metrics))
    return batch
