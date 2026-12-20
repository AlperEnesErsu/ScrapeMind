"""Connect with ORCID: the OAuth round trip through our own routes.

orcid.org is never reached: `routes.exchange_code` is monkeypatched.
"""

from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import text

from app.core.auth.strategies.local import LocalAuthStrategy
from app.core.models.audit import AuditLog
from app.core.models.user import User
from app.modules.academic import routes as academic_routes
from app.modules.academic.models import IdentifierType, UserIdentifier
from app.modules.academic.orcid_oauth import OrcidExchangeError
from app.modules.academic.service import add_identifier

ORCID = "0000-0002-1825-0097"
CONNECT = "/academic/profile/identifiers/orcid/connect"
CALLBACK = "/academic/profile/identifiers/orcid/callback"
TAB = "/settings/workspace?tab=identifiers"


def _wipe(db):
    db.session.execute(text("DELETE FROM notifications"))
    db.session.execute(text("DELETE FROM audit_logs"))
    db.session.execute(text("DELETE FROM user_identifiers"))
    db.session.execute(text("DELETE FROM identifier_types"))
    db.session.query(User).filter_by(username="other").delete()
    db.session.commit()


@pytest.fixture
def orcid_env(monkeypatch):
    monkeypatch.setenv("ORCID_CLIENT_ID", "APP-TEST")
    monkeypatch.setenv("ORCID_CLIENT_SECRET", "secret-test")
    monkeypatch.setenv("ORCID_BASE_URL", "https://sandbox.orcid.org")


@pytest.fixture
def setup(db, auth_client):
    _wipe(db)
    db.session.add(
        IdentifierType(
            code="orcid",
            name="ORCID",
            validation_regex=r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$",
            verification_method="oauth",
        )
    )
    client, uid = auth_client
    # Flash text is asserted on its English msgid.
    db.session.get(User, uid).locale = "en"
    db.session.commit()
    yield client, uid
    _wipe(db)


@pytest.fixture
def other(db, setup):
    u = User(
        username="other",
        email="other@example.test",
        full_name="Other",
        password_hash=LocalAuthStrategy.hash_password("x12345678"),
        locale="en",
    )
    db.session.add(u)
    db.session.commit()
    return u


def _set_state(client, state="s-123"):
    with client.session_transaction() as sess:
        sess["orcid_oauth_state"] = state
    return state


def _fake_exchange(monkeypatch, orcid=ORCID):
    calls = []

    def fake(code, redirect_uri):
        calls.append(code)
        return {"orcid": orcid, "name": "Josiah Carberry"}

    monkeypatch.setattr(academic_routes, "exchange_code", fake)
    return calls


def _exchange_must_not_run(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("exchange_code must not be called")

    monkeypatch.setattr(academic_routes, "exchange_code", boom)


def _flashes(client):
    with client.session_transaction() as sess:
        return [m for _, m in sess.get("_flashes", [])]


def test_connect_redirects_to_orcid_with_state(setup, orcid_env):
    client, _ = setup
    resp = client.get(CONNECT)
    assert resp.status_code == 302
    loc = resp.headers["Location"]
    assert loc.startswith("https://sandbox.orcid.org/oauth/authorize?")
    state = parse_qs(urlparse(loc).query)["state"][0]
    with client.session_transaction() as sess:
        assert sess["orcid_oauth_state"] == state


def test_callback_verifies_and_audits(db, setup, orcid_env, monkeypatch):
    client, uid = setup
    _fake_exchange(monkeypatch)
    state = _set_state(client)
    resp = client.get(f"{CALLBACK}?code=c&state={state}")
    assert resp.status_code == 302
    assert TAB in resp.headers["Location"]
    row = UserIdentifier.query.filter_by(value=ORCID).one()
    assert row.user_id == uid and row.is_verified is True
    assert AuditLog.query.filter_by(action="user.identifier_verified").count() == 1
    with client.session_transaction() as sess:
        assert "orcid_oauth_state" not in sess


def test_callback_logs_eviction(db, setup, other, orcid_env, monkeypatch):
    client, uid = setup
    add_identifier(other, "orcid", ORCID)
    _fake_exchange(monkeypatch)
    state = _set_state(client)
    client.get(f"{CALLBACK}?code=c&state={state}")
    assert AuditLog.query.filter_by(action="user.identifier_evicted").count() == 1
    assert UserIdentifier.query.filter_by(value=ORCID).one().user_id == uid


def test_callback_rejects_bad_state(db, setup, orcid_env, monkeypatch):
    client, _ = setup
    _exchange_must_not_run(monkeypatch)
    _set_state(client, "right")
    resp = client.get(f"{CALLBACK}?code=c&state=wrong")
    assert resp.status_code == 302
    assert "ORCID connection could not be verified. Please try again." in _flashes(client)
    assert UserIdentifier.query.filter_by(value=ORCID).count() == 0
    assert AuditLog.query.filter_by(action="user.identifier_verify_failed").count() == 1


def test_callback_rejects_missing_state(db, setup, orcid_env, monkeypatch):
    client, _ = setup
    _exchange_must_not_run(monkeypatch)
    resp = client.get(f"{CALLBACK}?code=c&state=anything")
    assert resp.status_code == 302
    assert UserIdentifier.query.filter_by(value=ORCID).count() == 0


def test_callback_state_is_single_use(db, setup, orcid_env, monkeypatch):
    client, _ = setup
    calls = _fake_exchange(monkeypatch)
    state = _set_state(client)
    client.get(f"{CALLBACK}?code=c&state={state}")
    client.get(f"{CALLBACK}?code=c&state={state}")
    assert calls == ["c"]


def test_callback_access_denied(db, setup, orcid_env, monkeypatch):
    client, _ = setup
    _exchange_must_not_run(monkeypatch)
    state = _set_state(client)
    resp = client.get(f"{CALLBACK}?error=access_denied&state={state}")
    assert resp.status_code == 302
    assert "ORCID connection was cancelled." in _flashes(client)
    assert UserIdentifier.query.filter_by(value=ORCID).count() == 0


def test_callback_exchange_failure(db, setup, orcid_env, monkeypatch):
    client, _ = setup

    def fail(code, redirect_uri):
        raise OrcidExchangeError("down")

    monkeypatch.setattr(academic_routes, "exchange_code", fail)
    state = _set_state(client)
    client.get(f"{CALLBACK}?code=c&state={state}")
    assert "ORCID could not be reached. Please try again later." in _flashes(client)
    assert UserIdentifier.query.filter_by(value=ORCID).count() == 0


def test_callback_refused_when_verified_elsewhere(db, setup, other, orcid_env, monkeypatch):
    from app.modules.academic.service import verify_orcid

    client, _ = setup
    verify_orcid(other, ORCID)
    _fake_exchange(monkeypatch)
    state = _set_state(client)
    client.get(f"{CALLBACK}?code=c&state={state}")
    assert "This ORCID is already verified on another account." in _flashes(client)
    assert UserIdentifier.query.filter_by(value=ORCID).one().user_id == other.id


def test_routes_404_when_not_configured(db, setup, monkeypatch):
    client, _ = setup
    monkeypatch.delenv("ORCID_CLIENT_ID", raising=False)
    monkeypatch.delenv("ORCID_CLIENT_SECRET", raising=False)
    assert client.get(CONNECT).status_code == 404
    assert client.get(f"{CALLBACK}?code=c&state=s").status_code == 404
    page = client.get(TAB).get_data(as_text=True)
    assert 'data-testid="orcid-connect"' not in page


def test_tab_shows_connect_button_when_configured(db, setup, orcid_env):
    client, _ = setup
    page = client.get(TAB).get_data(as_text=True)
    assert 'data-testid="orcid-connect"' in page


def test_manual_add_of_held_orcid_suggests_connect(db, setup, other, orcid_env):
    client, _ = setup
    add_identifier(other, "orcid", ORCID)
    resp = client.post(
        "/academic/profile/identifiers/add?lang=en", data={"type_code": "orcid", "value": ORCID}
    )
    body = resp.get_data(as_text=True)
    assert "registered on another account but not verified" in body


def test_callback_after_session_ended_says_so(db, setup, orcid_env, monkeypatch):
    """No state in the session at all (it expired while the user was on
    orcid.org) is not a forgery: say what happened."""
    client, _ = setup
    _exchange_must_not_run(monkeypatch)
    resp = client.get(f"{CALLBACK}?code=c&state=anything")
    assert resp.status_code == 302
    assert "Your session ended during ORCID sign-in. Please try again." in _flashes(client)
    reasons = [
        a.changes.get("reason")
        for a in AuditLog.query.filter_by(action="user.identifier_verify_failed")
    ]
    assert reasons == ["state_missing"]


def test_unverified_badge_hidden_when_flow_off(db, setup, monkeypatch):
    """With no way to verify, an "Unverified" badge on an ORCID only nags."""
    client, uid = setup
    monkeypatch.delenv("ORCID_CLIENT_ID", raising=False)
    monkeypatch.delenv("ORCID_CLIENT_SECRET", raising=False)
    add_identifier(db.session.get(User, uid), "orcid", ORCID)
    page = client.get(TAB + "&lang=en").get_data(as_text=True)
    assert ORCID in page
    assert "Unverified" not in page


def test_unverified_badge_shown_when_flow_on(db, setup, orcid_env):
    client, uid = setup
    add_identifier(db.session.get(User, uid), "orcid", ORCID)
    page = client.get(TAB + "&lang=en").get_data(as_text=True)
    assert "Unverified" in page
