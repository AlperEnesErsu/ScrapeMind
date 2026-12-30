"""`service.compare`: the researcher comparison table — "you" (verified ORCID
only) next to the authors you follow, measured at the same moment.

OpenAlex is never reached: `author_metrics.metrics_for` is monkeypatched on
the module that reads it.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import text

from app.core.models.user import User
from app.modules.academic.models import IdentifierType
from app.modules.academic.service import add_identifier, verify_orcid
from app.modules.scrape.models import AuthorGroup, AuthorGroupMember, UserAuthor
from app.modules.scrape.service import author_metrics
from app.modules.scrape.service import compare as cmp
from app.modules.scrape.service.author_metrics import MetricsBatch

ORCID = "0000-0002-1825-0097"
SELF = "A5000000001"
TODAY = date(2026, 12, 20)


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
def user(db, auth_client, monkeypatch):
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
    db.session.commit()
    _, uid = auth_client
    yield db.session.get(User, uid)
    _wipe(db)


def _verify(db, user):
    ident = verify_orcid(user, ORCID).identifier
    ident.openalex_author_id = SELF
    db.session.commit()
    return ident


def _follow(db, user, name, openalex_id, active=True):
    row = UserAuthor(user_id=user.id, author_name=name, openalex_id=openalex_id, active=active)
    db.session.add(row)
    db.session.commit()
    return row


def _m(cited, works=1, h=1, i10=0, by_year=None):
    return {
        "name": None,
        "works_count": works,
        "cited_by_count": cited,
        "h_index": h,
        "i10_index": i10,
        "by_year": by_year if by_year is not None else {},
    }


def _metrics(monkeypatch, found=None, not_found=(), failed=False):
    calls: list[list[str]] = []

    def fake(ids):
        calls.append(list(ids))
        return MetricsBatch(
            found={i: v for i, v in (found or {}).items() if i in ids},
            not_found={i for i in not_found if i in ids},
            failed=failed,
        )

    monkeypatch.setattr(author_metrics, "metrics_for", fake)
    return calls


def _build(user, group=None, sort="cited_by_count"):
    return cmp.build_comparison(user, group=group, sort=sort, today=TODAY)


def test_no_verified_orcid(db, user, monkeypatch):
    add_identifier(user, "orcid", ORCID)
    calls = _metrics(monkeypatch)
    result = _build(user)
    assert result.status == "no_orcid"
    assert result.rows == []
    assert calls == []


def test_openalex_disabled(db, user, monkeypatch):
    _verify(db, user)
    monkeypatch.setenv("SCRAPE_SOURCES", "arxiv")
    calls = _metrics(monkeypatch)
    assert _build(user).status == "openalex_disabled"
    assert calls == []


def test_self_and_followed_rows_ranked(db, user, monkeypatch):
    _verify(db, user)
    _follow(db, user, "Prof X", "A1")
    _follow(db, user, "Dr Y", "A2")
    _follow(db, user, "Doc Z", "A3")
    _metrics(monkeypatch, {SELF: _m(640), "A1": _m(3210), "A2": _m(590), "A3": _m(180)})
    result = _build(user)
    assert result.status == "ok"
    assert [r.openalex_id for r in result.rows] == ["A1", SELF, "A2", "A3"]
    assert result.rows[1].is_self is True
    assert result.rank == 2
    assert result.ranked == 4
    assert result.failed is False


def test_paused_follow_included(db, user, monkeypatch):
    _verify(db, user)
    _follow(db, user, "Paused", "A1", active=False)
    _metrics(monkeypatch, {SELF: _m(1), "A1": _m(2)})
    assert {r.openalex_id for r in _build(user).rows} == {SELF, "A1"}


def test_group_limits_set(db, user, monkeypatch):
    _verify(db, user)
    a1 = _follow(db, user, "In group", "A1")
    _follow(db, user, "Not in group", "A2")
    group = AuthorGroup(user_id=user.id, name="Lab")
    db.session.add(group)
    db.session.commit()
    db.session.add(AuthorGroupMember(group_id=group.id, user_author_id=a1.id))
    db.session.commit()
    _metrics(monkeypatch, {SELF: _m(1), "A1": _m(2), "A2": _m(3)})
    assert {r.openalex_id for r in _build(user, group=group).rows} == {SELF, "A1"}


def test_self_followed_appears_once(db, user, monkeypatch):
    _verify(db, user)
    _follow(db, user, "Me as followed", SELF)
    _metrics(monkeypatch, {SELF: _m(5)})
    rows = _build(user).rows
    assert len(rows) == 1
    assert rows[0].is_self is True


def test_unresolved_follow_counted_not_listed(db, user, monkeypatch):
    _verify(db, user)
    _follow(db, user, "No id", None)
    _metrics(monkeypatch, {SELF: _m(5)})
    result = _build(user)
    assert [r.openalex_id for r in result.rows] == [SELF]
    assert result.unresolved_follows == 1


def test_none_values_sort_last_and_skip_rank(db, user, monkeypatch):
    _verify(db, user)
    _follow(db, user, "B", "A1")
    _follow(db, user, "A", "A2")
    _metrics(monkeypatch, {"A1": _m(10), "A2": _m(10)}, not_found=[SELF])
    result = _build(user)
    # Ties by name, self (no value) last.
    assert [r.openalex_id for r in result.rows] == ["A2", "A1", SELF]
    assert result.rows[-1].not_found is True
    assert result.rows[-1].cited_by_count is None
    assert result.rank is None
    assert result.ranked == 2


def test_failed_batch_is_reported(db, user, monkeypatch):
    _verify(db, user)
    _follow(db, user, "X", "A1")
    _metrics(monkeypatch, {}, failed=True)
    result = _build(user)
    assert result.failed is True
    assert len(result.rows) == 2
    assert all(r.cited_by_count is None and not r.not_found for r in result.rows)


def test_year_columns_use_today(db, user, monkeypatch):
    _verify(db, user)
    _follow(db, user, "No 2026 yet", "A1")
    _metrics(
        monkeypatch,
        {SELF: _m(1, by_year={"2026": 2, "2025": 170}), "A1": _m(1, by_year={"2025": 3})},
    )
    result = cmp.build_comparison(user, group=None, sort="cited_by_count", today=date(2026, 1, 3))
    rows = {r.openalex_id: r for r in result.rows}
    assert (rows[SELF].cited_this_year, rows[SELF].cited_last_year) == (2, 170)
    assert (rows["A1"].cited_this_year, rows["A1"].cited_last_year) == (0, 3)
    assert result.year == 2026


def test_sort_by_other_column(db, user, monkeypatch):
    _verify(db, user)
    _follow(db, user, "X", "A1")
    _metrics(monkeypatch, {SELF: _m(1, h=9), "A1": _m(100, h=2)})
    result = _build(user, sort="h_index")
    assert result.sort == "h_index"
    assert result.rank == 1


def test_unknown_sort_falls_back(db, user, monkeypatch):
    _verify(db, user)
    _metrics(monkeypatch, {SELF: _m(1)})
    assert _build(user, sort="drop table").sort == "cited_by_count"


def test_compare_enabled_defaults_true_and_tolerates_garbage(db, user):
    from app.core.settings.service import set_system_setting

    assert cmp.compare_enabled() is True
    set_system_setting("researcher_compare_enabled", "abc")
    assert cmp.compare_enabled() is True
    set_system_setting("researcher_compare_enabled", False)
    assert cmp.compare_enabled() is False


def test_toggle_registered_default_true():
    from app.core.settings.toggle_registry import all_system_toggles

    toggle = next(t for t in all_system_toggles() if t.key == "researcher_compare_enabled")
    assert toggle.default is True


def test_unresolvable_self_is_looked_up_once(db, user, monkeypatch):
    """A verified ORCID OpenAlex does not know must not cost a lookup on every
    view or sort click."""
    from app.modules.scrape import ratelimit
    from app.modules.scrape.sources import openalex_source

    class _FakeRedis:
        def __init__(self):
            self.store = {}

        def get(self, key):
            return self.store.get(key)

        def setex(self, key, ttl, value):
            self.store[key] = value

    fake = _FakeRedis()
    monkeypatch.setattr(ratelimit, "_client", lambda: fake)
    verify_orcid(user, ORCID)
    lookups = []
    monkeypatch.setattr(openalex_source, "fetch_author", lambda v: lookups.append(v) or None)
    _metrics(monkeypatch)
    assert _build(user).status == "unresolved"
    assert _build(user).status == "unresolved"
    assert len(lookups) == 1


def test_self_followed_under_other_id_appears_once(db, user, monkeypatch):
    """Following your own ORCID counts as "you" even when the follow resolved
    to a different (merged) OpenAlex id, or to none."""
    _verify(db, user)
    merged = UserAuthor(user_id=user.id, author_name="Me, older id", openalex_id="A9", orcid=ORCID)
    db.session.add(merged)
    db.session.commit()
    _metrics(monkeypatch, {SELF: _m(5), "A9": _m(5)})
    result = _build(user)
    assert [r.openalex_id for r in result.rows] == [SELF]
    merged.openalex_id = None
    db.session.commit()
    assert _build(user).unresolved_follows == 0


def test_tied_rows_share_the_rank(db, user, monkeypatch):
    """Level with someone is not behind them because their name comes first."""
    _verify(db, user)
    _follow(db, user, "Ahead", "A1")
    _follow(db, user, "Level", "A2")
    _metrics(monkeypatch, {SELF: {**_m(10), "name": "Zed"}, "A1": _m(20), "A2": _m(10)})
    result = _build(user)
    assert [r.openalex_id for r in result.rows] == ["A1", "A2", SELF]
    assert result.rank == 2


def test_failed_self_lookup_is_not_called_unknown(db, user, monkeypatch):
    """OpenAlex not answering is not OpenAlex saying "no such author": the page
    must not tell the researcher their profile does not exist."""
    from app.modules.scrape.sources import openalex_source

    def down(_value):
        raise RuntimeError("openalex down")

    verify_orcid(user, ORCID)
    monkeypatch.setattr(openalex_source, "fetch_author", down)
    _metrics(monkeypatch)
    assert _build(user).status == "lookup_failed"
