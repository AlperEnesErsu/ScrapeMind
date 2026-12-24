"""Notification retention — purge rows past the configured age.

Every scan digest, saved-search alert, citation alert and finished report adds
a row, and nothing ever removed one. `NOTIFICATION_RETENTION_DAYS` caps how far
back we keep them (default 180 days, 0 = keep forever); the nightly
`core.purge_notifications` Celery task calls :func:`purge_expired`.

Unread rows go too. Keeping them would leave the table unbounded for exactly
the accounts that grow it fastest: the ones nobody signs in to any more. What a
notification announces (a paper, a report) lives in its own table and stays.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from flask import current_app

from app.core.models.notification import Notification
from app.extensions import db

logger = structlog.get_logger()


def purge_expired(retention_days: int | None = None) -> int:
    """Delete notifications older than the retention window. Returns rows removed.

    `retention_days` overrides config when given; <= 0 disables the purge.
    """
    if retention_days is None:
        retention_days = int(current_app.config.get("NOTIFICATION_RETENTION_DAYS", 0))
    if retention_days <= 0:
        return 0

    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    deleted = Notification.query.filter(Notification.created_at < cutoff).delete(
        synchronize_session=False
    )
    db.session.commit()
    if deleted:
        logger.info("notifications_purged", deleted=deleted, retention_days=retention_days)
    return deleted
