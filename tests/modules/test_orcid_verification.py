"""ORCID ownership rules: who may hold an ORCID once it can be proven.

A verified claim (through ORCID OAuth) wins over an unverified one on another
account; a verified claim elsewhere is never taken over.
"""

import pytest
from sqlalchemy import text

from app.core.auth.strategies.local import LocalAuthStrategy
from app.core.models.notification import Notification
from app.core.models.user import User
from app.modules.academic.models import IdentifierType, UserIdentifier
from app.modules.academic.service import add_identifier, verified_orcid, verify_orcid

ORCID = "0000-0002-1825-0097"


def _wipe(db):
    db.session.execute(text("DELETE FROM notifications"))
    db.session.execute(text("DELETE FROM user_identifiers"))
    db.session.execute(text("DELETE FROM identifier_types"))
    db.session.execute(text("DELETE FROM user_settings"))
    db.session.execute(text("DELETE FROM oauth_accounts"))
    db.session.execute(text("DELETE FROM user_roles"))
    db.session.query(User).delete()
    db.session.commit()


@pytest.fixture
def users(db):
    _wipe(db)
    db.session.add(
        IdentifierType(
            code="orcid",
            name="ORCID",
            validation_regex=r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$",
            verification_method="oauth",
        )
    )
    a = User(
        username="alice",
        email="alice@example.test",
        full_name="Alice",
        password_hash=LocalAuthStrategy.hash_password("x12345678"),
        locale="tr",
    )
    b = User(
        username="bob",
        email="bob@example.test",
        full_name="Bob",
        password_hash=LocalAuthStrategy.hash_password("x12345678"),
        locale="en",
    )
    db.session.add_all([a, b])
    db.session.commit()
    yield a, b
    _wipe(db)


def _orcid_rows(db):
    return db.session.query(UserIdentifier).filter_by(value=ORCID).all()


def test_verify_new_orcid_is_stored_verified(db, users):
    a, _ = users
    res = verify_orcid(a, ORCID)
    assert res.error is None
    assert res.identifier.is_verified is True
    assert res.identifier.verified_at is not None
    assert res.identifier.user_id == a.id


def test_verify_upgrades_own_unverified_row(db, users):
    a, _ = users
    ident, _ = add_identifier(a, "orcid", ORCID)
    res = verify_orcid(a, ORCID)
    assert res.identifier.id == ident.id
    assert res.identifier.is_verified is True
    assert len(_orcid_rows(db)) == 1


def test_verify_evicts_other_users_unverified_claim(db, users):
    a, b = users
    add_identifier(b, "orcid", ORCID)
    res = verify_orcid(a, ORCID)
    assert res.error is None
    assert res.evicted_user_ids == [b.id]
    rows = _orcid_rows(db)
    assert [r.user_id for r in rows] == [a.id]
    assert Notification.query.filter_by(user_id=b.id).count() == 1


def test_eviction_notice_is_in_the_evicted_users_language(db, users):
    a, b = users
    add_identifier(b, "orcid", ORCID)
    verify_orcid(a, ORCID)
    note = Notification.query.filter_by(user_id=b.id).one()
    assert note.title == "Your ORCID was removed"
    assert ORCID in note.message


def test_verify_refused_when_verified_elsewhere(db, users):
    a, b = users
    verify_orcid(b, ORCID)
    res = verify_orcid(a, ORCID)
    assert res.error == "This ORCID is already verified on another account."
    assert res.identifier is None
    rows = _orcid_rows(db)
    assert [r.user_id for r in rows] == [b.id]
    assert rows[0].is_verified is True


def test_verified_claim_of_deleted_account_does_not_lock_out_owner(db, users):
    """A deactivated account can never give the ORCID back; the real owner
    must still be able to prove it."""
    from datetime import UTC, datetime

    a, b = users
    verify_orcid(b, ORCID)
    b.deleted_at = datetime.now(UTC)
    db.session.commit()
    res = verify_orcid(a, ORCID)
    assert res.error is None
    assert res.evicted_user_ids == [b.id]
    assert [r.user_id for r in _orcid_rows(db)] == [a.id]


def test_verify_twice_is_idempotent(db, users):
    a, _ = users
    first = verify_orcid(a, ORCID)
    again = verify_orcid(a, ORCID)
    assert again.already_verified is True
    assert again.identifier.id == first.identifier.id


def test_verify_rejects_malformed_orcid(db, users):
    a, _ = users
    res = verify_orcid(a, "1234")
    assert res.error == "Value does not match the expected format."
    assert res.identifier is None


def test_verified_orcid_ignores_unverified(db, users):
    a, _ = users
    add_identifier(a, "orcid", ORCID)
    assert verified_orcid(a) is None
    verify_orcid(a, ORCID)
    assert verified_orcid(a).value == ORCID


def test_concurrent_verify_loses_cleanly(db, users, monkeypatch):
    """Two accounts verify the same iD at once: the second insert trips the
    unique constraint. That is a refusal, not a 500."""
    from sqlalchemy.exc import IntegrityError

    from app.modules.academic import service as academic_service

    a, _ = users
    real_commit = academic_service.db.session.commit
    tripped = []

    def racing_commit():
        if not tripped:
            tripped.append(True)
            raise IntegrityError("INSERT", {}, Exception("uq_id_type_value"))
        return real_commit()

    monkeypatch.setattr(academic_service.db.session, "commit", racing_commit)
    res = verify_orcid(a, ORCID)
    assert res.error == "This ORCID is already verified on another account."
    assert res.identifier is None
    monkeypatch.undo()
    assert _orcid_rows(db) == []
