"""Notifications are purged past the retention window, read or not."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.core.models.notification import Notification
from app.core.models.user import User
from app.core.notification_retention import purge_expired


@pytest.fixture
def recipient(db):
    name = f"noti-{uuid.uuid4().hex[:8]}"
    user = User(username=name, email=f"{name}@example.test", full_name="Noti", is_active=True)
    db.session.add(user)
    db.session.commit()
    now = datetime.now(UTC)
    for title, days, is_read in (
        ("old read", 200, True),
        ("old unread", 200, False),
        ("recent read", 10, True),
        ("recent unread", 0, False),
    ):
        db.session.add(
            Notification(
                user_id=user.id,
                title=title,
                message="m",
                is_read=is_read,
                created_at=now - timedelta(days=days),
            )
        )
    db.session.commit()
    yield user
    db.session.rollback()
    Notification.query.filter_by(user_id=user.id).delete()
    db.session.delete(user)
    db.session.commit()


def _titles(user):
    return {n.title for n in Notification.query.filter_by(user_id=user.id)}


def test_only_rows_past_the_window_go(recipient):
    assert purge_expired(retention_days=180) >= 2
    assert _titles(recipient) == {"recent read", "recent unread"}


def test_zero_keeps_everything(recipient):
    assert purge_expired(retention_days=0) == 0
    assert len(_titles(recipient)) == 4


def test_the_task_reads_the_configured_window(app, recipient, monkeypatch):
    from app.tasks.core_tasks import purge_notifications

    monkeypatch.setitem(app.config, "NOTIFICATION_RETENTION_DAYS", 5)
    purge_notifications.delay().get()
    assert _titles(recipient) == {"recent unread"}


def test_the_purge_is_scheduled_and_routed():
    from app.tasks import TASK_ROUTES
    from app.tasks.schedule import BEAT_SCHEDULE

    assert "core.purge_notifications" in {entry["task"] for entry in BEAT_SCHEDULE.values()}
    assert TASK_ROUTES["core.purge_notifications"] == {"queue": "io"}
