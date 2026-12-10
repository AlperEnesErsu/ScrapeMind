"""ORCID OAuth (OpenID, `openid` scope) — proves a user owns an ORCID iD.

Only the iD leaves this module. ORCID's access token lives twenty years and
we have no use for it, so it is read past and never stored or logged. The iD
is taken from the server-to-server token response, never from anything the
browser sends: a callback parameter can be forged, the token response cannot.

Configuration (read with `os.getenv`, like the other source credentials):
  ORCID_CLIENT_ID, ORCID_CLIENT_SECRET — a Public API client; both required.
  ORCID_BASE_URL — https://orcid.org (default) or https://sandbox.orcid.org.

`requests` is used at module level so tests can monkeypatch
`orcid_oauth.requests.post`.
"""

import os
import re
from urllib.parse import urlencode

import requests
import structlog

logger = structlog.get_logger(__name__)

ORCID_RE = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$")
TOKEN_TIMEOUT = 15


class OrcidExchangeError(Exception):
    """The authorization code could not be turned into a valid ORCID iD."""


def _base_url() -> str:
    return (os.getenv("ORCID_BASE_URL") or "https://orcid.org").rstrip("/")


def orcid_configured() -> bool:
    return bool(os.getenv("ORCID_CLIENT_ID") and os.getenv("ORCID_CLIENT_SECRET"))


def authorize_url(state: str, redirect_uri: str) -> str:
    query = urlencode(
        {
            "client_id": os.getenv("ORCID_CLIENT_ID", ""),
            "response_type": "code",
            "scope": "openid",
            "redirect_uri": redirect_uri,
            "state": state,
        }
    )
    return f"{_base_url()}/oauth/authorize?{query}"


def exchange_code(code: str, redirect_uri: str) -> dict:
    """POST the code to ORCID's token endpoint; return {"orcid", "name"}."""
    try:
        resp = requests.post(
            f"{_base_url()}/oauth/token",
            data={
                "client_id": os.getenv("ORCID_CLIENT_ID", ""),
                "client_secret": os.getenv("ORCID_CLIENT_SECRET", ""),
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
            },
            headers={"Accept": "application/json"},
            timeout=TOKEN_TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        # Never log the body: on success it carries the tokens.
        logger.warning("orcid_token_exchange_failed", error=type(exc).__name__)
        raise OrcidExchangeError(type(exc).__name__) from exc

    orcid = payload.get("orcid") if isinstance(payload, dict) else None
    if not isinstance(orcid, str) or not ORCID_RE.match(orcid):
        logger.warning("orcid_token_response_without_id")
        raise OrcidExchangeError("no valid orcid in token response")
    name = payload.get("name")
    return {"orcid": orcid, "name": name if isinstance(name, str) else None}
