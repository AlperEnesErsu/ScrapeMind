"""Times are stored in UTC and shown in the site's timezone.

`strftime` in a template prints the stored value as is, so the users page said
07:07 for a sign-in the overview page showed at 10:07.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.models.audit import AuditLog
from app.core.models.user import User

APP = Path(__file__).resolve().parents[2] / "app"


def test_no_template_prints_a_time_with_strftime():
    offenders = [
        f"{path.relative_to(APP)}:{n}"
        for path in APP.rglob("*.html")
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(r"strftime\([^)]*%H", line)
    ]
    assert not offenders, "use `| datetimeformat(...)`, which converts from UTC: " + str(offenders)


def test_account_page_shows_the_last_sign_in_in_local_time(db, auth_client):
    client, uid = auth_client
    db.session.get(User, uid).last_login_at = datetime(2026, 7, 1, 22, 30, tzinfo=UTC)
    db.session.commit()

    page = client.get("/settings/profile?tab=account").get_data(as_text=True)
    assert "02.07.2026 01:30" in page  # Europe/Istanbul, UTC+3
    assert "01.07.2026 22:30" not in page


@pytest.fixture
def late_night_entry(db, auth_client):
    client, uid = auth_client
    db.session.get(User, uid).is_superuser = True
    db.session.add(
        AuditLog(
            user_id=uid,
            action="test.late_night",
            created_at=datetime(2026, 7, 1, 22, 30, tzinfo=UTC),
        )
    )
    db.session.commit()
    yield client
    AuditLog.query.filter_by(action="test.late_night").delete()
    db.session.commit()


@pytest.mark.parametrize(("day", "listed"), [("2026-07-02", True), ("2026-07-01", False)])
def test_audit_date_filter_uses_the_day_the_page_shows(late_night_entry, day, listed):
    page = late_night_entry.get(
        f"/admin/audit/?action=test.late_night&date_from={day}&date_to={day}"
    ).get_data(as_text=True)
    assert ("02.07.2026 01:30" in page) is listed
