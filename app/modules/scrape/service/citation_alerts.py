"""Weekly citation alert: tell a verified researcher who cited their papers.

Spec: docs/superpowers/specs/2026-12-19-citation-alerts-design.md

Exactness comes from `known_citations`, not from dates. A work's rising
`cited_by_count` only says *something* changed; the full list of citing
works is then fetched and diffed against every citing work already known,
so a late-indexed citation with an old publication date is still news, and
a citation that was there at baseline never is.

Everything that is not news is recorded silently: the first run, a work the
researcher just published, a work whose citing list has not been loaded yet
(`seeded=False`), a falling count, and a change of verified identity.

Order matters (PR #71): deliver the notification first, then mark what it
announced. If marking fails, the worst case is the same citation announced
again next week; the other order would lose it.
"""

from __future__ import annotations

import structlog
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.models.user import User
from app.extensions import db
from app.modules.academic.models import UserIdentifier
from app.modules.scrape.models import KnownCitation, ResearcherWorkCitation
from app.modules.scrape.ratelimit import SourceThrottledError

logger = structlog.get_logger(__name__)

#: Works whose citing list is fetched in one run; news first, then silent seeding.
MAX_WORKS_PER_RUN = 30
#: Of those, slots kept for silent seeding while any work waits for it, so
#: an author whose papers rise every week cannot starve the backlog.
SEED_SLOTS = 5
#: Citation lines in one notification; the rest become "and N more".
MAX_LINES = 10
#: Rows per INSERT into `known_citations`. Seeding can be tens of thousands
#: of rows; chunks keep each statement under any driver's bind-parameter cap.
_REMEMBER_CHUNK = 5000
_TITLE_MAX = 512


def identity_key(ident: UserIdentifier) -> str:
    """The verified identity a user's citation rows were built for."""
    verified_at = ident.verified_at.isoformat() if ident.verified_at else ""
    return f"{ident.id}:{verified_at}:{ident.openalex_author_id}"


def _openalex_enabled() -> bool:
    from app.modules.scrape.service import source_prefs

    return "openalex" in source_prefs.enabled_sources()


def _remember(user_id: int, pairs: list[tuple[str, str]]) -> None:
    """Record citing works as known. A pair already there (another run got
    there first) is success, not an error."""
    if not pairs:
        return
    rows = [
        {"user_id": user_id, "cited_work_id": cited, "citing_work_id": citing}
        for cited, citing in pairs
    ]
    for start in range(0, len(rows), _REMEMBER_CHUNK):
        stmt = pg_insert(KnownCitation.__table__).values(rows[start : start + _REMEMBER_CHUNK])
        db.session.execute(stmt.on_conflict_do_nothing(constraint="uq_known_citation"))
    db.session.commit()


def _line(item: dict, cited_title: str) -> str:
    meta = ", ".join(str(p) for p in (item.get("first_author"), item.get("year")) if p)
    head = f"«{item.get('title') or item['id']}»"
    if meta:
        head = f"{head} ({meta})"
    return f"{head} → «{cited_title}»"


def _notify(user: User, news: list[tuple[dict, str]]) -> None:
    from flask_babel import force_locale
    from flask_babel import gettext as _

    from app.core.i18n.utils import recipient_locale
    from app.core.models import notification as notification_module

    ordered = sorted(news, key=lambda pair: pair[0].get("year") or 0, reverse=True)
    lines = [_line(item, cited_title) for item, cited_title in ordered[:MAX_LINES]]
    with force_locale(recipient_locale(user)):
        title = _("New citations to your papers")
        if len(ordered) > MAX_LINES:
            lines.append(_("and %(count)d more", count=len(ordered) - MAX_LINES))
    notification_module.add_notification(user.id, title, "\n".join(lines))


def check_citations(user: User) -> dict:
    """One weekly pass for one user. Returns an `apply_scan_result` dict."""
    from app.modules.academic.service import verified_orcid
    from app.modules.scrape.sources import openalex_source

    ident = verified_orcid(user)
    if ident is None:
        return {"reason": "no_verified_orcid"}
    if not ident.openalex_author_id:
        return {"reason": "no_author"}
    if not _openalex_enabled():
        return {"reason": "openalex_disabled"}

    me = ident.openalex_author_id
    key = identity_key(ident)

    try:
        works = openalex_source.author_work_counts(me)
    except SourceThrottledError:
        return {"reason": "throttled"}
    except Exception:  # noqa: BLE001 — OpenAlex down is next week's retry
        logger.warning("citation_counts_failed", user_id=user.id)
        return {"reason": "fetch_failed"}

    # A different verified identity: everything known so far belongs to
    # someone (or some verification) else. Start over, silently.
    stale = ResearcherWorkCitation.query.filter(
        ResearcherWorkCitation.user_id == user.id, ResearcherWorkCitation.identity_key != key
    )
    if stale.count():
        stale.delete(synchronize_session=False)
        KnownCitation.query.filter_by(user_id=user.id).delete(synchronize_session=False)
        db.session.commit()

    rows = {
        r.openalex_work_id: r for r in ResearcherWorkCitation.query.filter_by(user_id=user.id).all()
    }
    current = {w["id"]: w for w in works}
    for wid, work in current.items():
        row = rows.get(wid)
        if row is None:
            row = ResearcherWorkCitation(
                user_id=user.id,
                identity_key=key,
                openalex_work_id=wid,
                title=(work["title"] or wid)[:_TITLE_MAX],
                cited_by_count=work["cited_by_count"],
                seeded=work["cited_by_count"] == 0,
            )
            db.session.add(row)
            rows[wid] = row
        elif work["cited_by_count"] < row.cited_by_count:
            row.cited_by_count = work["cited_by_count"]
    db.session.commit()

    rising = sorted(
        (
            rows[wid]
            for wid, work in current.items()
            if rows[wid].seeded and work["cited_by_count"] > rows[wid].cited_by_count
        ),
        key=lambda r: current[r.openalex_work_id]["cited_by_count"] - r.cited_by_count,
        reverse=True,
    )
    unseeded = [rows[wid] for wid in current if not rows[wid].seeded]
    seed_share = min(SEED_SLOTS, len(unseeded))
    news_share = min(len(rising), MAX_WORKS_PER_RUN - seed_share)
    queue = rising[:news_share] + unseeded[: MAX_WORKS_PER_RUN - news_share]

    news: list[tuple[dict, str]] = []
    to_remember: list[tuple[str, str]] = []
    advanced: list[ResearcherWorkCitation] = []
    failed = 0
    for row in queue:
        wid = row.openalex_work_id
        try:
            citing = openalex_source.citing_works(wid)
        except SourceThrottledError:
            # The budget is spent for everyone: asking again for each
            # remaining work would only fail the same way.
            logger.info("citing_works_throttled", user_id=user.id, work_id=wid)
            failed += 1
            break
        except Exception:  # noqa: BLE001 — leave the row alone, retry next week
            logger.warning("citing_works_failed", user_id=user.id, work_id=wid)
            failed += 1
            continue
        known = {
            k.citing_work_id
            for k in KnownCitation.query.filter_by(user_id=user.id, cited_work_id=wid).all()
        }
        fresh = [item for item in citing if item["id"] not in known]
        if row.seeded:
            news.extend((item, row.title) for item in fresh if me not in item["author_ids"])
        to_remember.extend((wid, item["id"]) for item in fresh)
        advanced.append(row)

    if news:
        _notify(user, news)
    try:
        _remember(user.id, to_remember)
        for row in advanced:
            row.cited_by_count = current[row.openalex_work_id]["cited_by_count"]
            row.seeded = True
        db.session.commit()
    except Exception:  # noqa: BLE001
        # Delivery already happened. Raising would hand this to the task's
        # retry, which would send the same notification again minutes later;
        # leaving the counts unadvanced means next week redoes it instead.
        db.session.rollback()
        logger.exception("citation_marking_failed", user_id=user.id)
        failed += 1

    return {
        "hits": len(news),
        "new": len(news),
        "sources": {"openalex": -1 if failed else len(news)},
    }
