"""Weekly citation alert: who cited a verified researcher's papers this week.

OpenAlex is never reached: `author_work_counts` and `citing_works` are
monkeypatched on `openalex_source`. Spec:
docs/superpowers/specs/2026-12-19-citation-alerts-design.md
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from app.core.models.notification import Notification
from app.core.models.user import User
from app.modules.academic.models import IdentifierType
from app.modules.academic.service import verify_orcid
from app.modules.scrape.models import KnownCitation, ResearcherWorkCitation
from app.modules.scrape.ratelimit import SourceThrottledError
from app.modules.scrape.service import citation_alerts as ca
from app.modules.scrape.sources import openalex_source

ORCID = "0000-0002-1825-0097"
ME = "A1"


def _wipe(db):
    db.session.rollback()
    for table in (
        "known_citations",
        "researcher_work_citations",
        "notifications",
        "audit_logs",
        "user_identifiers",
        "identifier_types",
    ):
        db.session.execute(text(f"DELETE FROM {table}"))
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
    _, uid = auth_client
    u = db.session.get(User, uid)
    u.locale = "en"
    db.session.commit()
    ident = verify_orcid(u, ORCID).identifier
    ident.openalex_author_id = ME
    db.session.commit()
    yield u
    _wipe(db)


class FakeOpenAlex:
    """`counts` is the author's works; `citing[work]` is a list of citing
    ids (or full dicts), or an exception to raise."""

    def __init__(self, monkeypatch):
        self.counts: dict[str, int] = {}
        self.citing: dict[str, object] = {}
        self.counts_error: Exception | None = None
        self.count_calls = 0
        self.citing_calls: list[str] = []
        monkeypatch.setattr(openalex_source, "author_work_counts", self._counts)
        monkeypatch.setattr(openalex_source, "citing_works", self._citing)

    def _counts(self, author_id):
        self.count_calls += 1
        if self.counts_error:
            raise self.counts_error
        return [
            {"id": w, "title": f"Paper {w}", "cited_by_count": c} for w, c in self.counts.items()
        ]

    def _citing(self, work_id):
        self.citing_calls.append(work_id)
        value = self.citing.get(work_id, [])
        if isinstance(value, Exception):
            raise value
        out = []
        for item in value:
            if isinstance(item, dict):
                out.append(item)
            else:
                out.append(
                    {
                        "id": item,
                        "title": f"Citing {item}",
                        "year": 2026,
                        "first_author": "Ada Lovelace",
                        "author_ids": ["A9"],
                    }
                )
        return out


@pytest.fixture
def oa(monkeypatch):
    return FakeOpenAlex(monkeypatch)


def _notes(user):
    return Notification.query.filter_by(user_id=user.id).order_by(Notification.id).all()


def _known(user):
    return {
        (k.cited_work_id, k.citing_work_id)
        for k in KnownCitation.query.filter_by(user_id=user.id).all()
    }


def _row(user, work):
    return ResearcherWorkCitation.query.filter_by(user_id=user.id, openalex_work_id=work).one()


def _seed(user, oa, counts, citing):
    """First run: silent baseline."""
    oa.counts = dict(counts)
    oa.citing = dict(citing)
    ca.check_citations(user)
    assert _notes(user) == []


def test_first_run_is_silent(db, user, oa):
    oa.counts = {"W1": 3, "W2": 0}
    oa.citing = {"W1": ["C1", "C2", "C3"]}
    ca.check_citations(user)
    assert _notes(user) == []
    assert _row(user, "W1").seeded is True and _row(user, "W1").cited_by_count == 3
    assert _row(user, "W2").seeded is True
    assert _known(user) == {("W1", "C1"), ("W1", "C2"), ("W1", "C3")}
    assert oa.citing_calls == ["W1"]


def test_new_citation_is_announced_once(db, user, oa):
    _seed(user, oa, {"W1": 3}, {"W1": ["C1", "C2", "C3"]})
    oa.counts = {"W1": 4}
    oa.citing = {"W1": ["C4", "C1", "C2", "C3"]}
    result = ca.check_citations(user)
    notes = _notes(user)
    assert len(notes) == 1
    assert "Citing C4" in notes[0].message and "Paper W1" in notes[0].message
    assert ("W1", "C4") in _known(user)
    assert _row(user, "W1").cited_by_count == 4
    assert result["new"] == 1

    ca.check_citations(user)
    assert len(_notes(user)) == 1


def test_old_dated_late_citation_is_announced(db, user, oa):
    _seed(user, oa, {"W1": 3}, {"W1": ["C1", "C2", "C3"]})
    oa.counts = {"W1": 4}
    # Sorted by publication date: the late-indexed one is old, so it sits
    # in the middle of the list, not at the top.
    oa.citing = {"W1": ["C1", "C2", "C_old", "C3"]}
    ca.check_citations(user)
    assert "Citing C_old" in _notes(user)[0].message


def test_baseline_citation_is_never_new(db, user, oa):
    _seed(user, oa, {"W1": 1}, {"W1": ["C1"]})
    oa.counts = {"W1": 2}
    oa.citing = {"W1": ["C9", "C1"]}
    ca.check_citations(user)
    message = _notes(user)[0].message
    assert "Citing C9" in message and "Citing C1" not in message


def test_self_citation_is_not_announced_nor_retried(db, user, oa):
    _seed(user, oa, {"W1": 1}, {"W1": ["C1"]})
    self_cite = {
        "id": "C5",
        "title": "My own follow-up",
        "year": 2026,
        "first_author": "Me",
        "author_ids": ["A7", ME],
    }
    oa.counts = {"W1": 2}
    oa.citing = {"W1": [self_cite, "C1"]}
    ca.check_citations(user)
    assert _notes(user) == []
    assert ("W1", "C5") in _known(user)
    assert _row(user, "W1").cited_by_count == 2

    oa.counts = {"W1": 3}
    oa.citing = {"W1": ["C6", self_cite, "C1"]}
    ca.check_citations(user)
    message = _notes(user)[0].message
    assert "Citing C6" in message and "My own follow-up" not in message


def test_new_work_and_lower_count_are_silent(db, user, oa):
    _seed(user, oa, {"W1": 3}, {"W1": ["C1", "C2", "C3"]})
    oa.counts = {"W1": 2, "W2": 5}
    oa.citing = {"W1": ["C1", "C2"], "W2": ["D1", "D2", "D3", "D4", "D5"]}
    ca.check_citations(user)
    assert _notes(user) == []
    assert _row(user, "W1").cited_by_count == 2
    # The new work is seeded silently.
    assert _row(user, "W2").seeded is True
    assert ("W2", "D1") in _known(user)


def test_seed_failure_writes_nothing(db, user, oa):
    oa.counts = {"W1": 3}
    oa.citing = {"W1": RuntimeError("page 3 failed")}
    ca.check_citations(user)
    row = _row(user, "W1")
    assert row.seeded is False
    assert _known(user) == set()
    assert _notes(user) == []


def test_check_failure_keeps_count(db, user, oa):
    _seed(user, oa, {"W1": 3}, {"W1": ["C1", "C2", "C3"]})
    oa.counts = {"W1": 4}
    oa.citing = {"W1": RuntimeError("openalex down")}
    ca.check_citations(user)
    assert _notes(user) == []
    assert _row(user, "W1").cited_by_count == 3

    oa.citing = {"W1": ["C4", "C1", "C2", "C3"]}
    ca.check_citations(user)
    assert "Citing C4" in _notes(user)[0].message


def test_throttled_counts_write_nothing(db, user, oa):
    oa.counts_error = SourceThrottledError("openalex rate limit")
    result = ca.check_citations(user)
    assert result == {"reason": "throttled"}
    assert ResearcherWorkCitation.query.filter_by(user_id=user.id).count() == 0


def test_failed_counts_write_nothing(db, user, oa):
    oa.counts_error = RuntimeError("openalex down")
    result = ca.check_citations(user)
    assert result == {"reason": "fetch_failed"}
    assert ResearcherWorkCitation.query.filter_by(user_id=user.id).count() == 0


@pytest.mark.parametrize("change", ["author", "reverified"])
def test_identity_change_resets_silently(db, user, oa, change):
    _seed(user, oa, {"W1": 3}, {"W1": ["C1", "C2", "C3"]})
    from app.modules.academic.service import verified_orcid

    ident = verified_orcid(user)
    if change == "author":
        ident.openalex_author_id = "A2"
    else:
        ident.verified_at = datetime(2030, 1, 1, tzinfo=UTC)
    db.session.commit()

    oa.counts = {"W1": 5, "W3": 1}
    oa.citing = {"W1": ["C4", "C5", "C1", "C2", "C3"], "W3": ["E1"]}
    ca.check_citations(user)
    assert _notes(user) == []
    rows = ResearcherWorkCitation.query.filter_by(user_id=user.id).all()
    assert {r.identity_key for r in rows} == {ca.identity_key(ident)}
    assert _row(user, "W1").cited_by_count == 5
    assert ("W1", "C4") in _known(user)


def test_run_cap_puts_news_first(db, user, oa):
    _seed(user, oa, {"W0": 1}, {"W0": ["C1"]})
    oa.counts = {"W0": 2, **{f"N{i}": 1 for i in range(31)}}
    oa.citing = {"W0": ["C2", "C1"]}
    oa.citing_calls.clear()
    ca.check_citations(user)
    assert oa.citing_calls[0] == "W0"
    assert len(oa.citing_calls) == ca.MAX_WORKS_PER_RUN == 30
    unseeded = ResearcherWorkCitation.query.filter_by(user_id=user.id, seeded=False).count()
    assert unseeded == 2


def test_one_citing_work_two_cited_papers(db, user, oa):
    _seed(user, oa, {"W1": 0, "W2": 0}, {})
    oa.counts = {"W1": 1, "W2": 1}
    oa.citing = {"W1": ["C7"], "W2": ["C7"]}
    ca.check_citations(user)
    message = _notes(user)[0].message
    assert "Paper W1" in message and "Paper W2" in message
    assert {("W1", "C7"), ("W2", "C7")} <= _known(user)


def test_marking_conflict_is_success(db, user, oa, monkeypatch):
    _seed(user, oa, {"W1": 0}, {})
    oa.counts = {"W1": 1}
    oa.citing = {"W1": ["C4"]}

    from app.core.models import notification as notification_module

    real = notification_module.add_notification

    def racing(user_id, title, message):
        # Another run got there first, between our diff and our marking.
        db.session.add(KnownCitation(user_id=user_id, cited_work_id="W1", citing_work_id="C4"))
        db.session.commit()
        return real(user_id, title, message)

    monkeypatch.setattr(notification_module, "add_notification", racing)
    ca.check_citations(user)
    assert len(_notes(user)) == 1
    assert _row(user, "W1").cited_by_count == 1


def test_message_in_recipient_language(db, user, oa):
    user.locale = "tr"
    db.session.commit()
    _seed(user, oa, {"W1": 0}, {})
    oa.counts = {"W1": 1}
    oa.citing = {"W1": ["C1"]}
    ca.check_citations(user)
    assert _notes(user)[0].title == "Makalelerine yeni atıflar"


def test_message_caps_at_ten_lines(db, user, oa):
    _seed(user, oa, {"W1": 0}, {})
    oa.counts = {"W1": 12}
    oa.citing = {"W1": [f"C{i}" for i in range(12)]}
    ca.check_citations(user)
    note = _notes(user)[0]
    assert note.title == "New citations to your papers"
    lines = note.message.splitlines()
    assert len(lines) == 11
    assert lines[-1] == "and 2 more"
    assert lines[0] == "«Citing C0» (Ada Lovelace, 2026) → «Paper W1»"


def test_line_drops_missing_author_and_year(db, user, oa):
    _seed(user, oa, {"W1": 0}, {})
    oa.counts = {"W1": 1}
    oa.citing = {
        "W1": [{"id": "C1", "title": "Bare", "year": None, "first_author": None, "author_ids": []}]
    }
    ca.check_citations(user)
    assert _notes(user)[0].message == "«Bare» → «Paper W1»"


def test_unverified_orcid_makes_no_request(db, user, oa):
    from app.modules.academic.service import verified_orcid

    ident = verified_orcid(user)
    ident.is_verified = False
    db.session.commit()
    assert ca.check_citations(user) == {"reason": "no_verified_orcid"}
    assert oa.count_calls == 0


def test_unresolved_author_is_skipped(db, user, oa):
    from app.modules.academic.service import verified_orcid

    verified_orcid(user).openalex_author_id = None
    db.session.commit()
    assert ca.check_citations(user) == {"reason": "no_author"}
    assert oa.count_calls == 0
    assert ResearcherWorkCitation.query.filter_by(user_id=user.id).count() == 0


def test_openalex_disabled_is_skipped(db, user, oa, monkeypatch):
    monkeypatch.setenv("SCRAPE_SOURCES", "arxiv")
    assert ca.check_citations(user) == {"reason": "openalex_disabled"}
    assert oa.count_calls == 0


def test_marking_failure_does_not_raise_or_repeat(db, user, oa, monkeypatch):
    """Delivery already happened: a failed marking must not raise, or the
    task's retry would send the same notification again minutes later."""
    _seed(user, oa, {"W1": 0}, {})
    oa.counts = {"W1": 1}
    oa.citing = {"W1": ["C4"]}

    def broken(user_id, pairs):
        raise RuntimeError("statement timeout")

    monkeypatch.setattr(ca, "_remember", broken)
    result = ca.check_citations(user)
    assert len(_notes(user)) == 1
    assert result["sources"] == {"openalex": -1}
    assert _row(user, "W1").cited_by_count == 0


def test_known_citations_are_written_in_chunks(db, user, oa, monkeypatch):
    """Seeding can be thousands of rows: one statement per chunk keeps it
    under any driver's bind-parameter limit."""
    from sqlalchemy import event

    monkeypatch.setattr(ca, "_REMEMBER_CHUNK", 2)
    inserts = []

    def count(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO KNOWN_CITATIONS"):
            inserts.append(statement)

    engine = db.engine
    event.listen(engine, "before_cursor_execute", count)
    try:
        oa.counts = {"W1": 5}
        oa.citing = {"W1": ["C1", "C2", "C3", "C4", "C5"]}
        ca.check_citations(user)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(inserts) == 3
    assert len(_known(user)) == 5


def test_throttle_mid_run_stops_the_loop(db, user, oa):
    oa.counts = {"W1": 1, "W2": 1, "W3": 1}
    oa.citing = {w: SourceThrottledError("openalex rate limit") for w in ("W1", "W2", "W3")}
    result = ca.check_citations(user)
    assert len(oa.citing_calls) == 1
    assert result["sources"] == {"openalex": -1}
    assert ResearcherWorkCitation.query.filter_by(user_id=user.id, seeded=True).count() == 0


def test_seeding_keeps_a_share_of_the_run(db, user, oa):
    """A prolific author whose papers rise every week must not starve the
    works still waiting to be seeded."""
    _seed(user, oa, {f"W{i}": 0 for i in range(40)}, {})
    oa.counts = {**{f"W{i}": 1 for i in range(40)}, **{f"N{i}": 1 for i in range(10)}}
    oa.citing = {w: [f"C{w}"] for w in oa.counts}
    oa.citing_calls.clear()
    ca.check_citations(user)
    calls = oa.citing_calls
    assert len(calls) == ca.MAX_WORKS_PER_RUN
    assert sum(c.startswith("N") for c in calls) == ca.SEED_SLOTS == 5
    assert sum(c.startswith("W") for c in calls) == 25
