"""The researcher's own view: their verified ORCID, resolved to OpenAlex.

Only a *verified* ORCID counts (`academic.service.verified_orcid`). An
unverified one may belong to anyone, so it never gets a profile card, never
gets suggested as "your papers" and never enters any comparison.

Lives on the scrape side because it talks to OpenAlex; `academic` must not
import `scrape`. The academic OAuth callback reaches it through the
`orcid_verified_hooks` app extension that `scrape.routes` registers.

Resolution (ORCID -> OpenAlex author id) is stored on the identifier row, so
it costs one call per researcher, ever. The counts come from
`author_metrics.metrics_for`, the per-author cache the comparison page shares
(a day in Redis; with no Redis, a live call). The
dashboard never makes that call itself: it loads the card as a separate
HTMX fragment, so a slow OpenAlex delays the card, not the page.
"""

from __future__ import annotations

import structlog

from app.extensions import db
from app.modules.academic.models import UserIdentifier
from app.modules.scrape.service.author_metrics import metrics_for

logger = structlog.get_logger(__name__)

MISS_TTL = 3600
# A failed call says nothing about the author, so it is only a short back-off.
FAILED_TTL = 300
_FAILED = "failed"


def _openalex_enabled() -> bool:
    from app.modules.scrape.service import source_prefs

    return "openalex" in source_prefs.enabled_sources()


def lookup_author(ident: UserIdentifier) -> tuple[str | None, bool]:
    """(OpenAlex author id, failed) for a verified ORCID row, storing the id
    once resolved. `failed` is True when OpenAlex did not answer, which says
    nothing about whether the author exists."""
    if ident.openalex_author_id:
        return ident.openalex_author_id, False
    if not _openalex_enabled():
        return None, False
    # A lookup that led nowhere is remembered, so no caller spends the shared
    # budget on it every view.
    miss = _miss(ident.value)
    if miss:
        return None, miss == _FAILED

    from app.modules.scrape.sources import openalex_source

    try:
        # Read off the module at call time so tests can patch it.
        data = openalex_source.fetch_author(ident.value)
    except Exception:  # noqa: BLE001 — OpenAlex down/throttled is not our error
        logger.warning("researcher_profile_lookup_failed", value=ident.value)
        _mark_miss(ident.value, failed=True)
        return None, True
    if not data or not data.get("id"):
        _mark_miss(ident.value)
        return None, False
    ident.openalex_author_id = data["id"]
    db.session.commit()
    return ident.openalex_author_id, False


def resolve_openalex_author(ident: UserIdentifier) -> str | None:
    """Resolve and store the OpenAlex author id of a verified ORCID row."""
    return lookup_author(ident)[0]


def _miss(value: str) -> str | None:
    """Why the last lookup of `value` led nowhere, while that is remembered."""
    from app.modules.scrape.ratelimit import _client

    client = _client()
    if client is None:
        return None
    try:
        raw = client.get(f"researcher_profile:miss:{value}")
    except Exception:  # noqa: BLE001
        return None
    return raw.decode("utf-8") if isinstance(raw, bytes) else raw


def _mark_miss(value: str, *, failed: bool = False) -> None:
    from app.modules.scrape.ratelimit import _client

    client = _client()
    if client is None:
        return
    ttl, reason = (FAILED_TTL, _FAILED) if failed else (MISS_TTL, "1")
    try:
        client.setex(f"researcher_profile:miss:{value}", ttl, reason)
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

    author_id = resolve_openalex_author(ident)
    if author_id is None:
        return None
    counts: dict = {}
    if not _miss(author_id):
        # The same per-author cache the comparison page reads, so "you" shows
        # one citation total on both pages.
        batch = metrics_for([author_id])
        counts = batch.found.get(author_id) or {}
        if batch.failed:
            # Keep the card from retrying a down OpenAlex on every dashboard
            # view; the comparison page has no such back-off (one request
            # per explicit visit).
            _mark_miss(author_id, failed=True)
    return {
        "orcid": ident.value,
        "openalex_id": author_id,
        "works_count": counts.get("works_count"),
        "cited_by_count": counts.get("cited_by_count"),
    }


def on_orcid_verified(ident: UserIdentifier) -> None:
    """Hook run by the academic OAuth callback after a successful verify."""
    resolve_openalex_author(ident)
