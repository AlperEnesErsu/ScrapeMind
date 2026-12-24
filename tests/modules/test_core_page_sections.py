"""What modules add to core's pages: topbar search results, the user edit panel."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from app.core.auth.strategies.local import LocalAuthStrategy
from app.core.models.user import User
from app.modules.academic.service import add_user_keyword
from app.modules.scrape.service import link_user_paper, set_dismissed, upsert_paper
from app.modules.scrape.sources.payload import PaperPayload

PASSWORD = "Str0ngPass!"


def _user(db, **extra):
    name = f"sect-{uuid.uuid4().hex[:8]}"
    user = User(
        username=name,
        email=f"{name}@example.test",
        full_name="Section User",
        password_hash=LocalAuthStrategy.hash_password(PASSWORD),
        is_active=True,
        **extra,
    )
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def people(db):
    users = [_user(db, is_superuser=True), _user(db)]
    ids = [u.id for u in users]
    yield users
    db.session.rollback()
    for uid in ids:
        for table in ("user_papers", "user_keywords", "audit_logs", "user_sessions"):
            db.session.execute(text(f"DELETE FROM {table} WHERE user_id = :uid"), {"uid": uid})
        db.session.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
    db.session.execute(text("DELETE FROM papers WHERE source = 'section_test'"))
    db.session.execute(text("DELETE FROM keywords WHERE value LIKE 'zyxtopic%'"))
    db.session.commit()


def _sign_in(app, user):
    browser = app.test_client()
    browser.post("/auth/login", data={"username": user.username, "password": PASSWORD})
    return browser


def _paper(title):
    return upsert_paper(
        PaperPayload(
            source="section_test",
            external_id=uuid.uuid4().hex,
            title=title,
            abstract="",
            authors=[],
            url="https://example.test/p",
            pdf_url=None,
            published_at=datetime(2026, 9, 1, tzinfo=UTC),
            categories=[],
        )
    )


def test_search_finds_own_papers_and_topics_only(app, people):
    admin, member = people
    mine = link_user_paper(member, _paper("Zyxpaper mine"), matched_keyword=None)[0]
    hidden = link_user_paper(member, _paper("Zyxpaper hidden"), matched_keyword=None)[0]
    set_dismissed(hidden, True)
    link_user_paper(admin, _paper("Zyxpaper of someone else"), matched_keyword=None)
    add_user_keyword(member, "zyxtopic graphs")
    browser = _sign_in(app, member)

    papers = browser.get("/search?q=zyxpaper").get_data(as_text=True)
    assert "Zyxpaper mine" in papers
    assert f"/papers/{mine.id}" in papers
    assert "Zyxpaper hidden" not in papers
    assert "someone else" not in papers

    assert "zyxtopic graphs" in browser.get("/search?q=zyxtopic").get_data(as_text=True)


def test_search_with_no_hits_says_so(app, people):
    body = _sign_in(app, people[1]).get("/search?q=zyxnothing").get_data(as_text=True)
    assert "search-menu-empty" in body


def test_user_edit_page_shows_the_academic_profile(app, people):
    admin, member = people
    add_user_keyword(member, "zyxtopic panel")
    response = _sign_in(app, admin).get(f"/admin/users/{member.id}")
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "bi-person-vcard" in body
    assert "zyxtopic panel" in body
