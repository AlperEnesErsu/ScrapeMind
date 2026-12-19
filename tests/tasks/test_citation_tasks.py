"""Weekly citation alert task (spec: 2026-12-19-citation-alerts-design).

Same shape as `test_author_tasks.py`: the service function is monkeypatched
on the module the task imports it through, and the task runs eagerly.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from werkzeug.security import generate_password_hash

from app.core.models.user import User
from app.modules.academic.models import IdentifierType, UserIdentifier
from app.modules.scrape.models import ScanRun
from app.tasks import citation_tasks


def _make_user(db, name):
    user = User(
        username=name,
        email=f"{name}@example.test",
        full_name=name,
        password_hash=generate_password_hash("password123"),
        is_active=True,
    )
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def users(db):
    def wipe():
        db.session.rollback()
        db.session.execute(text("DELETE FROM user_identifiers"))
        db.session.execute(text("DELETE FROM identifier_types"))
        db.session.execute(
            text(
                "DELETE FROM scan_runs WHERE user_id IN "
                "(SELECT id FROM users WHERE email LIKE 'citetask%')"
            )
        )
        db.session.execute(text("DELETE FROM users WHERE email LIKE 'citetask%'"))
        db.session.commit()

    wipe()
    orcid = IdentifierType(code="orcid", name="ORCID", verification_method="oauth")
    db.session.add(orcid)
    db.session.commit()

    def with_orcid(user, value, *, verified):
        db.session.add(
            UserIdentifier(
                user_id=user.id,
                identifier_type_id=orcid.id,
                value=value,
                is_verified=verified,
            )
        )
        db.session.commit()

    verified = _make_user(db, "citetaskverified")
    with_orcid(verified, "0000-0002-1825-0097", verified=True)
    unverified = _make_user(db, "citetaskunverified")
    with_orcid(unverified, "0000-0002-1825-0098", verified=False)
    deleted = _make_user(db, "citetaskdeleted")
    with_orcid(deleted, "0000-0002-1825-0099", verified=True)
    from datetime import UTC, datetime

    deleted.deleted_at = datetime.now(UTC)
    db.session.commit()

    yield {"verified": verified, "unverified": unverified, "deleted": deleted}
    wipe()


def test_tasks_are_registered_and_routed_to_scrape():
    """A task module missing from app/tasks/__init__.py's import tuple is
    invisible to the worker and fails silently."""
    from app.tasks import TASK_ROUTES, celery_app

    assert "citations.check_for_user" in celery_app.tasks
    assert "citations.check_for_all_users" in celery_app.tasks
    assert TASK_ROUTES["citations.check_for_user"] == {"queue": "scrape"}
    assert TASK_ROUTES["citations.check_for_all_users"] == {"queue": "scrape"}


def test_weekly_beat_entry():
    from app.tasks.schedule import BEAT_SCHEDULE

    entry = BEAT_SCHEDULE["citations-weekly"]
    assert entry["task"] == "citations.check_for_all_users"
    # Monday 03:35 local: after authors (03:25), before feeds (03:45).
    assert entry["schedule"].hour == {3}
    assert entry["schedule"].minute == {35}
    assert entry["schedule"].day_of_week == {1}


def test_fan_out_reaches_only_verified(app, db, users, monkeypatch):
    seen = {}

    def fake_fan_out(task, *, user_ids=None, **kw):
        seen["ids"] = list(user_ids)
        return len(seen["ids"])

    monkeypatch.setattr(citation_tasks, "fan_out", fake_fan_out)
    assert citation_tasks.check_for_all_users() == {"queued": 1}
    assert seen["ids"] == [users["verified"].id]


def test_check_for_user_records_scan_run(app, db, users, monkeypatch):
    monkeypatch.setattr(
        "app.modules.scrape.service.check_citations",
        lambda user: {"hits": 1, "new": 1, "sources": {"openalex": 1}},
    )
    uid = users["verified"].id
    assert citation_tasks.check_for_user(uid)["new"] == 1
    run = ScanRun.query.filter_by(user_id=uid, kind="citations").one()
    assert run.status == "ok"
    assert run.new_items == 1


def test_missing_user_releases_lock(app, db, monkeypatch):
    released = []
    monkeypatch.setattr(
        "app.modules.scrape.service.release_user_lock",
        lambda uid, kind: released.append((uid, kind)),
    )
    assert citation_tasks.check_for_user(999_999_999) == {"reason": "user_missing"}
    assert released == [(999_999_999, "citations")]
