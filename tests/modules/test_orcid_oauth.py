"""ORCID OAuth client: the iD comes only from ORCID's token response."""

from urllib.parse import parse_qs, urlparse

import pytest
import requests

from app.modules.academic import orcid_oauth
from app.modules.academic.orcid_oauth import (
    OrcidExchangeError,
    authorize_url,
    exchange_code,
    orcid_configured,
)

SANDBOX = "https://sandbox.orcid.org"


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("ORCID_CLIENT_ID", "APP-TEST")
    monkeypatch.setenv("ORCID_CLIENT_SECRET", "secret-test")
    monkeypatch.setenv("ORCID_BASE_URL", SANDBOX)


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def json(self):
        return self._payload


def test_not_configured_without_both_values(monkeypatch):
    monkeypatch.setenv("ORCID_CLIENT_ID", "APP-TEST")
    monkeypatch.delenv("ORCID_CLIENT_SECRET", raising=False)
    assert orcid_configured() is False


def test_configured_with_both_values(configured):
    assert orcid_configured() is True


def test_authorize_url_shape(configured):
    url = authorize_url("st4te", "https://app.example.test/cb")
    assert url.startswith(SANDBOX + "/oauth/authorize?")
    q = parse_qs(urlparse(url).query)
    assert q["client_id"] == ["APP-TEST"]
    assert q["response_type"] == ["code"]
    assert q["scope"] == ["openid"]
    assert q["redirect_uri"] == ["https://app.example.test/cb"]
    assert q["state"] == ["st4te"]


def test_exchange_returns_orcid_and_name(configured, monkeypatch):
    seen = {}

    def fake_post(url, data=None, headers=None, timeout=None):
        seen.update(url=url, data=data, timeout=timeout)
        return _Resp(
            {"orcid": "0000-0002-1825-0097", "name": "Josiah Carberry", "access_token": "x"}
        )

    monkeypatch.setattr(orcid_oauth.requests, "post", fake_post)
    out = exchange_code("c0de", "https://app.example.test/cb")
    assert out == {"orcid": "0000-0002-1825-0097", "name": "Josiah Carberry"}
    assert seen["url"] == SANDBOX + "/oauth/token"
    assert seen["data"]["grant_type"] == "authorization_code"
    assert seen["data"]["code"] == "c0de"
    assert seen["data"]["redirect_uri"] == "https://app.example.test/cb"
    assert seen["timeout"]


@pytest.mark.parametrize("payload", [{}, {"orcid": "abc"}, {"orcid": None}])
def test_exchange_rejects_missing_or_bad_orcid(configured, monkeypatch, payload):
    monkeypatch.setattr(orcid_oauth.requests, "post", lambda *a, **k: _Resp(payload))
    with pytest.raises(OrcidExchangeError):
        exchange_code("c0de", "https://app.example.test/cb")


def test_exchange_network_error_raises(configured, monkeypatch):
    def boom(*a, **k):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(orcid_oauth.requests, "post", boom)
    with pytest.raises(OrcidExchangeError):
        exchange_code("c0de", "https://app.example.test/cb")


def test_exchange_http_error_raises(configured, monkeypatch):
    monkeypatch.setattr(
        orcid_oauth.requests, "post", lambda *a, **k: _Resp({"error": "invalid_grant"}, 400)
    )
    with pytest.raises(OrcidExchangeError):
        exchange_code("c0de", "https://app.example.test/cb")
