"""Input no form would send still gets a 4xx, never a 500.

Each request here answered 500 before. That is noise in the error tracker at
best; at worst it is how an ordinary action (re-creating a collection you
deleted) failed for good with no explanation.
"""

from __future__ import annotations

import pytest

HUGE = "99999999999999999999"


@pytest.fixture
def browser(app, auth_client):
    """A signed-in client that turns exceptions into responses, as in production."""
    client, uid = auth_client
    app.testing = False
    before = app.config["PROPAGATE_EXCEPTIONS"]
    app.config["PROPAGATE_EXCEPTIONS"] = False
    yield client, uid
    app.testing = True
    app.config["PROPAGATE_EXCEPTIONS"] = before


@pytest.mark.parametrize(
    "path",
    [
        f"/library/search?page={HUGE}",
        "/library/search?q=%00",
        "/papers/?q=%00",
    ],
)
def test_a_value_the_database_cannot_take_is_a_bad_request(browser, path):
    assert browser[0].get(path).status_code == 400


def test_the_last_representable_date_is_a_valid_filter(browser):
    response = browser[0].get("/library/search?from=0001-01-01&to=9999-12-31")
    assert response.status_code == 200


@pytest.mark.parametrize(
    "body", ["[1]", '"text"', "5", '{"username": 1, "password": 2}', '{"username": ["a"]}']
)
def test_the_token_endpoint_survives_any_json(browser, body):
    response = browser[0].post("/api/v1/auth/token", data=body, content_type="application/json")
    assert response.status_code in (401, 422)
    assert "error" in response.get_json()


def test_api_writes_survive_any_json(browser, db):
    from app.api.v1.tokens import issue_access_token
    from app.core.models.user import User

    client, uid = browser
    headers = {"Authorization": f"Bearer {issue_access_token(db.session.get(User, uid))[0]}"}
    for path in ("/api/v1/me/collections", "/api/v1/me/feeds"):
        for body in ("[1]", '{"name": {}, "url": []}', '{"name": null, "url": null}'):
            response = client.post(
                path, data=body, content_type="application/json", headers=headers
            )
            assert response.status_code == 422, (path, body)
    assert client.get(f"/api/v1/papers?page={HUGE}", headers=headers).status_code == 400


def test_a_numeric_code_is_read_as_text(app):
    from app.api.v1.payload import read_payload

    with app.test_request_context(json={"otp_code": 123456, "on": True, "note": "a\x00b"}):
        assert read_payload() == {"otp_code": "123456", "note": "ab"}


def test_a_deleted_role_gives_up_its_name(db):
    from app.core.models.role import Role
    from app.core.rbac.service import create_role, role_name_taken, soft_delete_role

    first = create_role("curator-x", None, [])
    assert role_name_taken("curator-x")
    assert not role_name_taken("curator-x", except_id=first.id)
    soft_delete_role(first)
    assert not role_name_taken("curator-x")
    second = create_role("curator-x", None, [])
    assert second.id != first.id

    Role.query.filter(Role.id.in_([first.id, second.id])).delete(synchronize_session=False)
    db.session.commit()


@pytest.mark.parametrize(
    "address", ["100.64.0.1", "100.100.100.200", "169.254.169.254", "10.0.0.1"]
)
def test_shared_carrier_space_is_not_public(address):
    import ipaddress

    from app.modules.scrape.net_guard import _is_blocked_ip

    assert _is_blocked_ip(ipaddress.ip_address(address))


@pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"])
def test_public_addresses_still_pass(address):
    import ipaddress

    from app.modules.scrape.net_guard import _is_blocked_ip

    assert not _is_blocked_ip(ipaddress.ip_address(address))
