"""The researcher's own view, built from their verified ORCID.

OpenAlex is never reached: `openalex_source.fetch_author` and
`openalex_source.author_metrics` are monkeypatched.
"""

import pytest
from sqlalchemy import text

from app.core.models.user import User
from app.modules.academic.models import IdentifierType, UserIdentifier
from app.modules.academic.service import add_identifier, verify_orcid
from app.modules.scrape.service import researcher as rp
from app.modules.scrape.sources import openalex_source

ORCID = "0000-0002-1825-0097"
AUTHOR = {
    "id": "A5000000001",
    "name": "Josiah Carberry",
    "orcid": ORCID,
    "works_count": 12,
    "cited_by_count": 340,
    "institution": None,
}


def _wipe(db):
    db.session.execute(text("DELETE FROM notifications"))
    db.session.execute(text("DELETE FROM audit_logs"))
    db.session.execute(text("DELETE FROM user_identifiers"))
    db.session.execute(text("DELETE FROM identifier_types"))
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


def _fake_author(monkeypatch, result=AUTHOR):
    calls = []

    def fake(value):
        calls.append(value)
        if isinstance(result, Exception):
            raise result
        return result

    def fake_metrics(ids):
        # Counts come from the batched metrics call (shared with the
        # comparison page); resolution still goes through fetch_author.
        calls.append(list(ids))
        if isinstance(result, Exception):
            raise result
        if not result:
            return {}
        return {
            result["id"]: {
                "name": result["name"],
                "works_count": result["works_count"],
                "cited_by_count": result["cited_by_count"],
                "h_index": 5,
                "i10_index": 4,
                "by_year": {},
            }
        }

    monkeypatch.setattr(openalex_source, "fetch_author", fake)
    monkeypatch.setattr(openalex_source, "author_metrics", fake_metrics)
    return calls


def test_resolves_and_stores_author_id(db, setup, monkeypatch):
    _, user = setup
    _fake_author(monkeypatch)
    ident = verify_orcid(user, ORCID).identifier
    assert rp.resolve_openalex_author(ident) == "A5000000001"
    assert db.session.get(UserIdentifier, ident.id).openalex_author_id == "A5000000001"


def test_openalex_failure_keeps_verification(db, setup, monkeypatch):
    _, user = setup
    _fake_author(monkeypatch, RuntimeError("openalex down"))
    ident = verify_orcid(user, ORCID).identifier
    assert rp.resolve_openalex_author(ident) is None
    row = db.session.get(UserIdentifier, ident.id)
    assert row.is_verified is True
    assert row.openalex_author_id is None


def test_profile_retries_resolution_when_missing(db, setup, monkeypatch):
    _, user = setup
    ident = verify_orcid(user, ORCID).identifier
    assert ident.openalex_author_id is None
    _fake_author(monkeypatch)
    prof = rp.researcher_profile(user)
    assert prof == {
        "orcid": ORCID,
        "openalex_id": "A5000000001",
        "works_count": 12,
        "cited_by_count": 340,
    }
    assert db.session.get(UserIdentifier, ident.id).openalex_author_id == "A5000000001"


def test_profile_counts_unknown_when_openalex_fails(db, setup, monkeypatch):
    _, user = setup
    ident = verify_orcid(user, ORCID).identifier
    ident.openalex_author_id = "A5000000001"
    db.session.commit()
    _fake_author(monkeypatch, RuntimeError("openalex down"))
    prof = rp.researcher_profile(user)
    assert prof["openalex_id"] == "A5000000001"
    assert prof["works_count"] is None and prof["cited_by_count"] is None


def test_profile_none_without_verified_orcid(db, setup, monkeypatch):
    _, user = setup
    add_identifier(user, "orcid", ORCID)
    calls = _fake_author(monkeypatch)
    assert rp.researcher_profile(user) is None
    assert calls == []


def test_profile_none_when_openalex_disabled(db, setup, monkeypatch):
    _, user = setup
    monkeypatch.setenv("SCRAPE_SOURCES", "arxiv")
    verify_orcid(user, ORCID)
    calls = _fake_author(monkeypatch)
    assert rp.researcher_profile(user) is None
    assert calls == []


def test_own_orcids_lists_only_verified(db, setup, app):
    from flask_login import login_user

    from app.modules.scrape import routes as scrape_routes

    _, user = setup
    add_identifier(user, "orcid", ORCID)
    with app.test_request_context():
        login_user(user)
        assert scrape_routes._authors_ctx()["own_orcids"] == []
        verify_orcid(user, ORCID)
        assert scrape_routes._authors_ctx()["own_orcids"] == [ORCID]


CARD = "/researcher-card"


def test_dashboard_card_shows_counts(db, setup, monkeypatch):
    client, user = setup
    _fake_author(monkeypatch)
    verify_orcid(user, ORCID)
    body = client.get(f"{CARD}?lang=en").get_data(as_text=True)
    assert 'data-testid="researcher-card"' in body
    assert "340" in body
    assert "/search/author/A5000000001" in body


def test_dashboard_index_never_calls_openalex(db, setup, monkeypatch):
    """The dashboard must not wait on OpenAlex: the card loads separately."""
    client, user = setup
    verify_orcid(user, ORCID)
    calls = _fake_author(monkeypatch)
    body = client.get("/?lang=en").get_data(as_text=True)
    assert calls == []
    assert f'hx-get="{CARD}"' in body


def test_dashboard_card_absent_without_verified_orcid(db, setup, monkeypatch):
    client, user = setup
    calls = _fake_author(monkeypatch)
    add_identifier(user, "orcid", ORCID)
    assert f'hx-get="{CARD}"' not in client.get("/?lang=en").get_data(as_text=True)
    body = client.get(f"{CARD}?lang=en").get_data(as_text=True)
    assert 'data-testid="researcher-card"' not in body
    assert calls == []


class _FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def setex(self, key, ttl, value):
        self.store[key] = value


def test_unresolvable_orcid_is_looked_up_once(db, setup, monkeypatch):
    """An ORCID OpenAlex does not know must not cost a call on every view."""
    from app.modules.scrape import ratelimit

    _, user = setup
    fake = _FakeRedis()
    monkeypatch.setattr(ratelimit, "_client", lambda: fake)
    verify_orcid(user, ORCID)
    calls = _fake_author(monkeypatch, None)
    assert rp.researcher_profile(user) is None
    assert rp.researcher_profile(user) is None
    assert len(calls) == 1


def test_failed_counts_lookup_is_not_retried_every_view(db, setup, monkeypatch):
    from app.modules.scrape import ratelimit

    _, user = setup
    fake = _FakeRedis()
    monkeypatch.setattr(ratelimit, "_client", lambda: fake)
    ident = verify_orcid(user, ORCID).identifier
    ident.openalex_author_id = "A5000000001"
    db.session.commit()
    calls = _fake_author(monkeypatch, RuntimeError("openalex down"))
    rp.researcher_profile(user)
    prof = rp.researcher_profile(user)
    assert prof["openalex_id"] == "A5000000001"
    assert len(calls) == 1


def test_identifiers_tab_links_my_papers(db, setup, monkeypatch):
    client, user = setup
    ident = verify_orcid(user, ORCID).identifier
    page = client.get("/settings/workspace?tab=identifiers").get_data(as_text=True)
    assert 'data-testid="orcid-my-papers"' not in page
    ident.openalex_author_id = "A5000000001"
    db.session.commit()
    page = client.get("/settings/workspace?tab=identifiers").get_data(as_text=True)
    assert 'data-testid="orcid-my-papers"' in page
    assert "/search/author/A5000000001" in page


def test_callback_runs_resolution_hook(db, setup, monkeypatch):
    from app.modules.academic import routes as academic_routes

    client, user = setup
    monkeypatch.setenv("ORCID_CLIENT_ID", "APP-TEST")
    monkeypatch.setenv("ORCID_CLIENT_SECRET", "secret-test")
    monkeypatch.setattr(
        academic_routes, "exchange_code", lambda code, uri: {"orcid": ORCID, "name": None}
    )
    _fake_author(monkeypatch)
    with client.session_transaction() as sess:
        sess["orcid_oauth_state"] = "s"
    client.get("/academic/profile/identifiers/orcid/callback?code=c&state=s")
    row = UserIdentifier.query.filter_by(value=ORCID).one()
    assert row.openalex_author_id == "A5000000001"


def test_card_and_compare_share_cache(db, setup, monkeypatch):
    """The card and the comparison page read one cache, so "you" never shows
    two different citation totals on two pages."""
    from app.modules.scrape import ratelimit
    from app.modules.scrape.service import author_metrics

    _, user = setup
    fake = _FakeRedis()
    monkeypatch.setattr(ratelimit, "_client", lambda: fake)
    ident = verify_orcid(user, ORCID).identifier
    ident.openalex_author_id = "A5000000001"
    db.session.commit()
    calls = _fake_author(monkeypatch)
    rp.researcher_profile(user)
    assert len(calls) == 1
    batch = author_metrics.metrics_for(["A5000000001"])
    assert len(calls) == 1
    assert batch.found["A5000000001"]["cited_by_count"] == 340


def test_failed_lookup_is_remembered_shorter_than_an_unknown_orcid(db, setup, monkeypatch):
    """One throttled call must not hide the card for an hour; an ORCID OpenAlex
    really does not know may."""
    from app.modules.scrape import ratelimit

    ttls = {}

    class _Redis(_FakeRedis):
        def setex(self, key, ttl, value):
            super().setex(key, ttl, value)
            ttls[key] = ttl

    _, user = setup
    key = f"researcher_profile:miss:{ORCID}"
    verify_orcid(user, ORCID)

    down = _Redis()
    monkeypatch.setattr(ratelimit, "_client", lambda: down)
    calls = _fake_author(monkeypatch, RuntimeError("openalex down"))
    assert rp.researcher_profile(user) is None
    assert rp.researcher_profile(user) is None
    assert len(calls) == 1
    assert ttls[key] == 300

    unknown = _Redis()
    monkeypatch.setattr(ratelimit, "_client", lambda: unknown)
    _fake_author(monkeypatch, None)
    assert rp.researcher_profile(user) is None
    assert ttls[key] == 3600
