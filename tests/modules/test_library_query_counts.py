"""Library pages must not run one query per paper, note or collection.

Counted at two sizes and compared, rather than against a fixed number: adding a
query to a page is fine, adding one per row is the bug.
"""

from __future__ import annotations

import pytest
from sqlalchemy import event

from app.modules.scrape.models import Collection, Paper, PaperNote, UserPaper


def _add(db, uid: int, start: int, count: int) -> None:
    papers = [
        Paper(
            source="arxiv",
            external_id=f"qc-{uid}-{i}",
            title=f"Paper {i}",
            abstract="text",
            authors=["A"],
            issn_l=f"0000-{i:04d}",
        )
        for i in range(start, start + count)
    ]
    db.session.add_all(papers)
    db.session.flush()
    links = [UserPaper(user_id=uid, paper_id=p.id, matched_keyword="k") for p in papers]
    db.session.add_all(links)
    db.session.flush()
    db.session.add_all([PaperNote(user_paper_id=link.id, body="n") for link in links])
    first = Collection.query.filter_by(user_id=uid, name="All").first()
    if first is None:
        first = Collection(user_id=uid, name="All")
        db.session.add(first)
    first.papers.extend(links)
    db.session.add_all(
        [Collection(user_id=uid, name=f"c{i}", papers=links[:1]) for i in range(start, start + 3)]
    )
    db.session.commit()


@pytest.fixture
def shelf(db, auth_client):
    client, uid = auth_client
    _add(db, uid, 0, 3)
    yield client, uid
    db.session.rollback()
    for coll in Collection.query.filter_by(user_id=uid):
        db.session.delete(coll)
    for link in UserPaper.query.filter_by(user_id=uid):
        db.session.delete(link)
    db.session.flush()
    Paper.query.filter(Paper.external_id.like(f"qc-{uid}-%")).delete(synchronize_session=False)
    db.session.commit()


def _count(db, client, path: str, **kwargs) -> int:
    client.get(path, **kwargs)  # warm the caches that live outside the request
    db.session.commit()
    db.session.expunge_all()
    seen = []

    def _note(_conn, _cursor, statement, *_rest):
        seen.append(statement)

    event.listen(db.engine, "before_cursor_execute", _note)
    try:
        assert client.get(path, **kwargs).status_code == 200
    finally:
        event.remove(db.engine, "before_cursor_execute", _note)
    return len(seen)


def test_queries_do_not_grow_with_the_library(db, shelf):
    from app.api.v1.tokens import issue_access_token
    from app.core.models.user import User

    client, uid = shelf
    detail = Collection.query.filter_by(user_id=uid, name="All").first().id
    token = issue_access_token(db.session.get(User, uid))[0]
    api = {"headers": {"Authorization": f"Bearer {token}"}}
    pages = {
        "/library/": {},
        "/library/?view=notes": {},
        "/library/collections": {},
        f"/library/collections/{detail}": {},
        "/api/v1/me/collections": api,
    }
    small = {path: _count(db, client, path, **kw) for path, kw in pages.items()}
    _add(db, uid, 100, 12)
    large = {path: _count(db, client, path, **kw) for path, kw in pages.items()}
    assert large == small


def test_collection_counts_are_right(db, shelf):
    from app.core.models.user import User
    from app.modules.scrape.collections_service import paper_counts

    _client, uid = shelf
    user = db.session.get(User, uid)
    by_name = {c.name: c.id for c in Collection.query.filter_by(user_id=uid)}
    counts = paper_counts(user)
    assert counts[by_name["All"]] == 3
    assert counts[by_name["c0"]] == 1
