"""Weekly citation alert tasks.

Same six-step shape as `author_tasks.ingest_for_user` -- user guard →
`acquire_user_lock` → `record_scan_run` → `apply_scan_result` → `self.retry`
→ `release_user_lock` -- with its own lock and scan kind (`"citations"`), so
each run shows up in the scan status panel.

Queue is `scrape`: this spends the same OpenAlex budget as the academic scan
and author following. Beat runs `check_for_all_users` on Mondays at 03:35,
after author following (03:25) and before feed linking (03:45). Times are
`BABEL_DEFAULT_TIMEZONE` (Europe/Istanbul), not UTC; see
`app/tasks/schedule.py`. Spec:
docs/superpowers/specs/2026-12-19-citation-alerts-design.md
"""

from __future__ import annotations

import structlog

from app.core.models.user import User
from app.tasks import celery_app
from app.tasks.fanout import fan_out

logger = structlog.get_logger()


@celery_app.task(name="citations.check_for_user", bind=True, max_retries=2)
def check_for_user(self, user_id: int, *, trigger: str = "auto", lock_held: bool = False) -> dict:
    """Look for new citations to one researcher's papers."""
    from app.modules.scrape.service import (
        acquire_user_lock,
        apply_scan_result,
        check_citations,
        record_scan_run,
        release_user_lock,
    )

    user = User.query.filter_by(id=user_id, deleted_at=None).first()
    if user is None:
        logger.warning("citation_check_user_missing", user_id=user_id)
        release_user_lock(user_id, "citations")
        return {"reason": "user_missing"}

    if not lock_held and not acquire_user_lock(user_id, "citations"):
        logger.info("citation_check_skip_locked", user_id=user_id)
        return {"reason": "already_running"}

    try:
        with record_scan_run(user_id, "citations", trigger=trigger) as run:
            result = check_citations(user)
            apply_scan_result(run, result)
        return result
    except Exception as exc:  # noqa: BLE001
        logger.exception("citation_check_failed", user_id=user_id)
        raise self.retry(exc=exc, countdown=60 * (self.request.retries + 1) ** 2)
    finally:
        release_user_lock(user_id, "citations")


def _verified_researcher_ids() -> list[int]:
    """Active users holding a verified, live ORCID -- the only ones the
    weekly check can do anything for."""
    from app.extensions import db
    from app.modules.academic.models import IdentifierType, UserIdentifier

    rows = (
        db.session.query(User.id)
        .join(UserIdentifier, UserIdentifier.user_id == User.id)
        .join(IdentifierType, IdentifierType.id == UserIdentifier.identifier_type_id)
        .filter(
            IdentifierType.code == "orcid",
            UserIdentifier.is_verified.is_(True),
            UserIdentifier.deleted_at.is_(None),
            User.deleted_at.is_(None),
            User.is_active.is_(True),
        )
        .distinct()
        .order_by(User.id)
        .all()
    )
    return [uid for (uid,) in rows]


@celery_app.task(name="citations.check_for_all_users")
def check_for_all_users() -> dict:
    """Fan out the weekly check to every verified researcher."""
    queued = fan_out(check_for_user, user_ids=_verified_researcher_ids())
    return {"queued": queued}
