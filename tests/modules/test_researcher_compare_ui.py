"""The researcher comparison page: a shell that never waits on OpenAlex, a
table fragment that does, and the admin switch that hides both."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.models.user import User
from app.modules.academic.models import IdentifierType
from app.modules.academic.service import verify_orcid
from app.modules.scrape.models import AuthorGroup, UserAuthor
from app.modules.scrape.service import author_metrics
from app.modules.scrape.service.author_metrics import MetricsBatch

ORCID = "0000-0002-1825-0097"
SELF = "A5000000001"
PAGE = "/papers/profile/compare"
TABLE = "/papers/profile/compare/table"


def _wipe(db):
    for table in (
        "author_group_members",
        "author_groups",
        "user_authors",
        "notifications",
        "audit_logs",
        "user_identifiers",
        "identifier_types",
    ):
        db.session.execute(text(f"DELETE FROM {table}"))
    db.session.execute(text("DELETE FROM system_settings WHERE key = 'researcher_compare_enabled'"))
    db.session.commit()


@pytest.fixture
def setup(db, auth_client, monkeypatch):
    _wipe(db)
    monkeypatch.setenv("SCRAPE_SOURCES", "arxiv,openalex")
    db.session.add(
        IdentifierType(
            code="orcid",
            name="ORCID",
            validation_regex=r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$",
            verification_method="oauth",
        )
    )
    client, uid = auth_client
    db.session.get(User, uid).locale = "en"
    db.session.commit()
    yield client, db.session.get(User, uid)
    _wipe(db)


def _verify(db, user):
    ident = verify_orcid(user, ORCID).identifier
    ident.openalex_author_id = SELF
    db.session.commit()


def _m(cited):
    return {
        "name": "Josiah Carberry",
        "works_count": 3,
        "cited_by_count": cited,
        "h_index": 2,
        "i10_index": 1,
        "by_year": {},
    }


def _metrics(monkeypatch, found=None, failed=False):
    calls = []

    def fake(ids):
        calls.append(list(ids))
        return MetricsBatch(
            found={i: v for i, v in (found or {}).items() if i in ids}, failed=failed
        )

    monkeypatch.setattr(author_metrics, "metrics_for", fake)
    return calls


def _follow(db, user, name, openalex_id):
    db.session.add(UserAuthor(user_id=user.id, author_name=name, openalex_id=openalex_id))
    db.session.commit()


def test_page_renders_and_does_not_fetch(db, setup, monkeypatch):
    client, user = setup
    _verify(db, user)
    calls = _metrics(monkeypatch)
    resp = client.get(f"{PAGE}?lang=en")
    assert resp.status_code == 200
    assert f'hx-get="{TABLE}' in resp.get_data(as_text=True)
    assert calls == []


def test_table_shows_rows_and_rank(db, setup, monkeypatch):
    client, user = setup
    _verify(db, user)
    _follow(db, user, "Prof Xavier", "A1")
    _metrics(monkeypatch, {SELF: _m(640), "A1": _m(3210)})
    body = client.get(f"{TABLE}?lang=en").get_data(as_text=True)
    assert 'data-testid="compare-self"' in body
    assert "Prof Xavier" in body
    assert "You rank 2 of 2" in body


def test_disabled_is_404(db, setup, monkeypatch):
    from app.core.settings.service import set_system_setting

    client, user = setup
    _verify(db, user)
    _metrics(monkeypatch, {SELF: _m(1)})
    assert 'data-testid="compare-link"' in client.get("/researcher-card?lang=en").get_data(
        as_text=True
    )
    set_system_setting("researcher_compare_enabled", False)
    assert client.get(PAGE).status_code == 404
    assert client.get(TABLE).status_code == 404
    card = client.get("/researcher-card?lang=en").get_data(as_text=True)
    assert 'data-testid="compare-link"' not in card


def test_foreign_group_is_404(db, setup, monkeypatch):
    client, user = setup
    _verify(db, user)
    _metrics(monkeypatch, {SELF: _m(1)})
    other = User.query.filter_by(username="cmpother").first() or User(
        username="cmpother", email="cmpother@example.test", full_name="Other", is_active=True
    )
    db.session.add(other)
    db.session.commit()
    group = AuthorGroup(user_id=other.id, name="Theirs")
    db.session.add(group)
    db.session.commit()
    try:
        assert client.get(f"{TABLE}?group={group.id}").status_code == 404
        assert client.get(f"{PAGE}?group={group.id}").status_code == 404
    finally:
        db.session.delete(group)
        db.session.delete(other)
        db.session.commit()


def test_unknown_sort_falls_back(db, setup, monkeypatch):
    client, user = setup
    _verify(db, user)
    _metrics(monkeypatch, {SELF: _m(1)})
    assert client.get(f"{TABLE}?sort=drop_table").status_code == 200


def test_no_orcid_shows_verify_link(db, setup, monkeypatch):
    client, _ = setup
    calls = _metrics(monkeypatch)
    body = client.get(f"{TABLE}?lang=en").get_data(as_text=True)
    assert "tab=identifiers" in body
    assert "<table" not in body
    assert calls == []


def test_failed_fetch_shows_notice(db, setup, monkeypatch):
    client, user = setup
    _verify(db, user)
    _metrics(monkeypatch, {}, failed=True)
    body = client.get(f"{TABLE}?lang=en").get_data(as_text=True)
    assert "Numbers could not be fetched right now." in body


def test_group_form_keeps_the_sort_the_table_shows(db, setup, monkeypatch):
    """A column click only swaps the table, so the sort the group form submits
    has to arrive with the table."""
    client, user = setup
    _verify(db, user)
    _metrics(monkeypatch)
    db.session.add(AuthorGroup(user_id=user.id, name="Lab"))
    db.session.commit()
    field = '<input type="hidden" name="sort" value="%s" form="compare-form">'
    page = client.get(f"{PAGE}?sort=works_count").get_data(as_text=True)
    assert 'id="compare-form"' in page
    assert page.count('name="sort"') == 1
    assert field % "works_count" in page[page.index('id="compare-table"') :]
    table = client.get(f"{TABLE}?sort=h_index").get_data(as_text=True)
    assert field % "h_index" in table


def test_failed_self_lookup_message(db, setup, monkeypatch):
    from app.modules.scrape.sources import openalex_source

    def down(_value):
        raise RuntimeError("openalex down")

    client, user = setup
    verify_orcid(user, ORCID)
    monkeypatch.setattr(openalex_source, "fetch_author", down)
    body = client.get(TABLE).get_data(as_text=True)
    assert "Numbers could not be fetched right now." in body
    assert "not found on OpenAlex" not in body
