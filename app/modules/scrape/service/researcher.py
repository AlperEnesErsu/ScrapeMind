"""The researcher's own view: their verified ORCID, resolved to OpenAlex.

Only a *verified* ORCID counts (`academic.service.verified_orcid`). An
unverified one may belong to anyone, so it never gets a profile card, never
gets suggested as "your papers" and never enters any comparison.

Lives on the scrape side because it talks to OpenAlex; `academic` must not
import `scrape`. The academic OAuth callback reaches it through the
`orcid_verified_hooks` app extension that `scrape.routes` registers.

Resolution (ORCID -> OpenAlex author id) is stored on the identifier row, so
it costs one call per researcher, ever. The counts change, so they are cached
in Redis for a day; with no Redis there is no cache, just a live call.
"""

from __future__ import annotations

import json

import structlog

from app.extensions import db
from app.modules.academic.models import UserIdentifier

logger = structlog.get_logger(__name__)

PROFILE_CACHE_TTL = 24 * 3600


def _cache_key(openalex_id: str) -> str:
    return f"researcher_profile:{openalex_id}"


def _openalex_enabled() -> bool:
    from app.modules.scrape.service import source_prefs

    return "openalex" in source_prefs.enabled_sources()


def _fetch(value: str) -> dict | None:
    """`fetch_author`, read off the module at call time so tests can patch it.
    Any failure is None: the profile degrades, verification never fails."""
    from app.modules.scrape.sources import openalex_source

    try:
        return openalex_source.fetch_author(value)
    except Exception:  # noqa: BLE001 — OpenAlex down/throttled is not our error
        logger.warning("researcher_profile_lookup_failed", value=value)
        return None


def resolve_openalex_author(ident: UserIdentifier) -> str | None:
    """Resolve and store the OpenAlex author id of a verified ORCID row."""
    if ident.openalex_author_id:
        return ident.openalex_author_id
    if not _openalex_enabled():
        return None
    data = _fetch(ident.value)
    if not data or not data.get("id"):
        return None
    author_id = data["id"]
    ident.openalex_author_id = author_id
    db.session.commit()
    _cache_put(author_id, data)
    return author_id


def _cache_get(openalex_id: str) -> dict | None:
    from app.modules.scrape.ratelimit import _client

    client = _client()
    if client is None:
        return None
    try:
        raw = client.get(_cache_key(openalex_id))
        return json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001 — a cache miss, never an error
        return None


def _cache_put(openalex_id: str, data: dict) -> None:
    from app.modules.scrape.ratelimit import _client

    client = _client()
    if client is None:
        return
    counts = {
        "works_count": data.get("works_count"),
        "cited_by_count": data.get("cited_by_count"),
    }
    try:
        client.setex(_cache_key(openalex_id), PROFILE_CACHE_TTL, json.dumps(counts))
    except Exception:  # noqa: BLE001
        pass


def researcher_profile(user) -> dict | None:
    """{"orcid", "openalex_id", "works_count", "cited_by_count"} for a user
    with a verified ORCID that resolves on OpenAlex; None otherwise. Counts
    are None when OpenAlex could not be reached."""
    from app.modules.academic.service import verified_orcid

    ident = verified_orcid(user)
    if ident is None or not _openalex_enabled():
        return None

    fresh: dict | None = None
    if not ident.openalex_author_id:
        fresh = _fetch(ident.value)
        if not fresh or not fresh.get("id"):
            return None
        ident.openalex_author_id = fresh["id"]
        db.session.commit()
        _cache_put(fresh["id"], fresh)

    author_id = ident.openalex_author_id
    counts = fresh or _cache_get(author_id)
    if counts is None:
        counts = _fetch(author_id)
        if counts:
            _cache_put(author_id, counts)
    counts = counts or {}
    return {
        "orcid": ident.value,
        "openalex_id": author_id,
        "works_count": counts.get("works_count"),
        "cited_by_count": counts.get("cited_by_count"),
    }


def on_orcid_verified(ident: UserIdentifier) -> None:
    """Hook run by the academic OAuth callback after a successful verify."""
    resolve_openalex_author(ident)
