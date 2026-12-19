"""Tables behind the weekly citation alert (spec: 2026-12-19-citation-alerts-design)."""

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash

from app.core.models.user import User
from app.modules.scrape.models import KnownCitation, ResearcherWorkCitation

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "migrations"
    / "versions"
    / "c3e5a7b9d1f2_citation_alerts.py"
)


def _wipe(db):
    db.session.rollback()
    db.session.execute(text("DELETE FROM known_citations"))
    db.session.execute(text("DELETE FROM researcher_work_citations"))
    db.session.execute(text("DELETE FROM users WHERE email = 'citeuser@example.test'"))
    db.session.commit()


@pytest.fixture
def a_user(db):
    _wipe(db)
    user = User(
        username="citeuser",
        email="citeuser@example.test",
        full_name="Cite User",
        password_hash=generate_password_hash("password123"),
        is_active=True,
    )
    db.session.add(user)
    db.session.commit()
    yield user
    _wipe(db)


def _work(user_id, work_id="W1"):
    return ResearcherWorkCitation(
        user_id=user_id,
        identity_key="1:2026-12-19T00:00:00+00:00:A1",
        openalex_work_id=work_id,
        title="A paper",
        cited_by_count=3,
    )


def test_known_citation_pair_is_unique(db, a_user):
    db.session.add(KnownCitation(user_id=a_user.id, cited_work_id="W1", citing_work_id="W9"))
    db.session.commit()
    db.session.add(KnownCitation(user_id=a_user.id, cited_work_id="W1", citing_work_id="W9"))
    with pytest.raises(IntegrityError):
        db.session.commit()


def test_work_row_is_unique_per_user(db, a_user):
    db.session.add(_work(a_user.id))
    db.session.commit()
    db.session.add(_work(a_user.id))
    with pytest.raises(IntegrityError):
        db.session.commit()


def test_new_work_row_starts_unseeded(db, a_user):
    row = _work(a_user.id)
    db.session.add(row)
    db.session.commit()
    assert row.seeded is False


def test_rows_go_with_the_user(db, a_user):
    uid = a_user.id
    db.session.add(_work(uid))
    db.session.add(KnownCitation(user_id=uid, cited_work_id="W1", citing_work_id="W9"))
    db.session.commit()
    db.session.expunge_all()
    db.session.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
    db.session.commit()
    assert ResearcherWorkCitation.query.filter_by(user_id=uid).count() == 0
    assert KnownCitation.query.filter_by(user_id=uid).count() == 0


def test_migration_follows_current_head():
    source = MIGRATION.read_text(encoding="utf-8")
    assert 'revision = "c3e5a7b9d1f2"' in source
    assert 'down_revision = "b2d4f6a8c0e1"' in source
