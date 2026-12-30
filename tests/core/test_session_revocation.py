"""Ending someone's access has to end it on every path.

Each test here reproduces a way back in that used to work after the account had
been locked, reset or signed out elsewhere.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.core.models.user import User

PASSWORD = "Str0ngPass!"


@pytest.fixture
def person(db):
    from app.core.auth.strategies.local import LocalAuthStrategy

    name = f"rev-{uuid.uuid4().hex[:8]}"
    user = User(
        username=name,
        email=f"{name}@example.test",
        full_name="Rev Oked",
        password_hash=LocalAuthStrategy.hash_password(PASSWORD),
        is_active=True,
    )
    db.session.add(user)
    db.session.commit()
    user_id = user.id
    yield user
    db.session.rollback()
    for table in ("audit_logs", "user_sessions", "oauth_accounts", "user_settings"):
        db.session.execute(text(f"DELETE FROM {table} WHERE user_id = :uid"), {"uid": user_id})
    db.session.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": user_id})
    db.session.commit()


def _sign_in(app, user, **extra):
    browser = app.test_client()
    browser.post("/auth/login", data={"username": user.username, "password": PASSWORD, **extra})
    assert _signed_in(browser)
    return browser


def _signed_in(browser) -> bool:
    return browser.get("/library/").status_code == 200


# -- signing out ------------------------------------------------------------


def test_another_site_cannot_sign_a_visitor_out(app, person):
    """A GET is what an <img> or a prefetch on any page can send."""
    browser = _sign_in(app, person)
    assert browser.get("/auth/logout").status_code == 405
    assert _signed_in(browser)


def test_signing_out_needs_the_csrf_token(app, person, monkeypatch):
    browser = _sign_in(app, person)
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
    assert browser.post("/auth/logout").status_code == 400
    assert _signed_in(browser)


def test_the_menu_button_signs_out(app, person, monkeypatch):
    import re

    browser = _sign_in(app, person)
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
    page = browser.get("/library/").get_data(as_text=True)
    form = re.search(r'<form method="post" action="/auth/logout".*?</form>', page, re.S)
    assert form, "no sign-out form in the topbar"
    token = re.search(r'name="csrf_token" value="([^"]+)"', form.group(0)).group(1)

    response = browser.post("/auth/logout", data={"csrf_token": token})
    assert response.status_code == 302
    assert not _signed_in(browser)


# -- remember me -----------------------------------------------------------


def test_remember_me_keeps_the_session_and_issues_no_bare_id_cookie(app, person):
    browser = app.test_client()
    response = browser.post(
        "/auth/login",
        data={"username": person.username, "password": PASSWORD, "remember_me": "y"},
    )
    cookies = response.headers.getlist("Set-Cookie")
    assert any(c.startswith("scrapemind_session=") and "Expires=" in c for c in cookies)
    assert not any(c.startswith("scrapemind_remember=") for c in cookies)


def test_without_remember_me_the_cookie_ends_with_the_browser(app, person):
    response = app.test_client().post(
        "/auth/login", data={"username": person.username, "password": PASSWORD}
    )
    cookies = [
        c for c in response.headers.getlist("Set-Cookie") if c.startswith("scrapemind_session=")
    ]
    assert cookies and not any("Expires=" in c for c in cookies)


def test_a_remember_cookie_from_before_no_longer_signs_in(app, person):
    from flask_login import encode_cookie

    with app.test_request_context():
        value = encode_cookie(str(person.id))
    browser = app.test_client()
    browser.set_cookie("scrapemind_remember", value)
    assert not _signed_in(browser)


# -- password --------------------------------------------------------------


def test_a_reset_link_works_once(app, db, person):
    from app.core.auth.service import (
        make_password_reset_token,
        reset_password,
        verify_password_reset_token,
    )

    token = make_password_reset_token(person)
    assert verify_password_reset_token(token).id == person.id
    reset_password(person, "An0therPass!")
    assert verify_password_reset_token(token) is None


def test_a_reset_lifts_a_timed_lock_but_not_an_admin_lock(db, person):
    from datetime import UTC, datetime, timedelta

    from app.core.auth.service import reset_password
    from app.core.users.service import lock_user

    person.is_locked, person.locked_until = True, datetime.now(UTC) + timedelta(minutes=5)
    db.session.commit()
    reset_password(person, PASSWORD)
    assert not person.effective_is_locked

    lock_user(person)
    reset_password(person, PASSWORD)
    assert person.effective_is_locked


def test_changing_the_password_signs_out_the_other_devices(app, person):
    here, elsewhere = _sign_in(app, person), _sign_in(app, person)
    here.post(
        "/settings/profile/password",
        data={
            "current_password": PASSWORD,
            "new_password": "An0therPass!",
            "new_password2": "An0therPass!",
            "confirm_password": "An0therPass!",
        },
    )
    assert _signed_in(here)
    assert not _signed_in(elsewhere)


# -- admin actions ---------------------------------------------------------


@pytest.mark.parametrize("action", ["lock_user", "soft_delete_user"])
def test_an_admin_action_ends_web_and_api_access(app, person, action):
    from app.api.v1.tokens import issue_access_token
    from app.core.users import service

    browser = _sign_in(app, person)
    headers = {"Authorization": f"Bearer {issue_access_token(person)[0]}"}
    assert browser.get("/api/v1/me", headers=headers).status_code == 200

    getattr(service, action)(person)
    assert not _signed_in(browser)
    assert browser.get("/api/v1/me", headers=headers).status_code == 401


def test_a_locked_account_cannot_finish_the_second_factor(app, db, person):
    import pyotp

    from app.core.auth.totp_service import enable_totp, generate_secret
    from app.core.users.service import lock_user

    secret = generate_secret()
    enable_totp(person, secret)
    browser = app.test_client()
    browser.post("/auth/login", data={"username": person.username, "password": PASSWORD})
    lock_user(person)
    browser.post("/auth/2fa", data={"code": pyotp.TOTP(secret).now()})
    assert not _signed_in(browser)


# -- second factor ---------------------------------------------------------


def test_new_recovery_codes_need_a_code(app, db, person):
    """A recovery code can switch 2FA off, so minting them is as sensitive."""
    import pyotp

    from app.core.auth.totp_service import enable_totp, generate_secret

    browser = _sign_in(app, person)
    secret = generate_secret()
    enable_totp(person, secret)
    before = list(person.totp_recovery_codes)
    url = "/settings/profile/security/recovery/regenerate"

    for data in ({}, {"code": "000000x"}):
        browser.post(url, data=data)
        db.session.refresh(person)
        assert person.totp_recovery_codes == before

    browser.post(url, data={"code": pyotp.TOTP(secret).now()})
    db.session.refresh(person)
    assert person.totp_recovery_codes != before


# -- OAuth -----------------------------------------------------------------


class _Provider:
    def __init__(self, userinfo=None, error=None):
        self._userinfo, self._error = userinfo, error

    def authorize_access_token(self):
        if self._error:
            raise self._error
        return {"access_token": "stub"}

    def userinfo(self, token=None):  # noqa: ARG002
        return self._userinfo


def test_a_locked_account_cannot_come_in_through_oauth(app, person, monkeypatch):
    from app.core.auth.strategies.oauth_base import _link_account
    from app.core.users.service import lock_user
    from app.extensions import oauth

    subject = f"sub-{person.username}"
    _link_account(person, "google", subject, person.email, {})
    lock_user(person)
    monkeypatch.setattr(oauth, "google", _Provider({"sub": subject}), raising=False)
    browser = app.test_client()
    browser.get("/auth/oauth/google/callback")
    assert not _signed_in(browser)


def test_cancelling_at_the_provider_returns_to_login(client, monkeypatch):
    from authlib.integrations.base_client.errors import OAuthError

    from app.extensions import oauth

    stub = _Provider(error=OAuthError(error="access_denied"))
    monkeypatch.setattr(oauth, "google", stub, raising=False)
    response = client.get("/auth/oauth/google/callback?error=access_denied")
    assert response.status_code == 302
    assert response.location.endswith("/auth/login")


@pytest.mark.parametrize("name", ["register", "_clients", "init_app"])
def test_an_authlib_attribute_is_not_a_provider(client, name):
    for path in (f"/auth/oauth/{name}", f"/auth/oauth/{name}/callback"):
        assert client.get(path).status_code == 302
