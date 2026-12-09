"""First-run guidance and locale gaps found by testing as a new user.

* Discover's empty state told a user who *had* interests to add some.
* The dashboard guide named PubMed as scanned by default; it is not.
* Source names ("YouTube Videos", "Web Reader") stayed English in Turkish,
  because the card templates printed `SOURCE_META` labels without `_()`.
* A paper's publication date printed with an English month name.
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.modules.academic.service import add_user_keyword
from app.modules.scrape.models import Paper, UserPaper


def _user(db, uid):
    from app.core.models.user import User

    return db.session.get(User, uid)


def _link(db, uid, **paper_fields):
    paper = Paper(**paper_fields)
    db.session.add(paper)
    db.session.commit()
    link = UserPaper(user_id=uid, paper_id=paper.id)
    db.session.add(link)
    db.session.commit()
    return link


def test_empty_discover_with_interests_offers_a_scan(auth_client, db):
    client, uid = auth_client
    add_user_keyword(_user(db, uid), "graph neural networks")

    body = client.get("/papers/?lang=en").get_data(as_text=True)

    assert "Your interests are set." in body
    assert 'data-testid="empty-run-now"' in body
    assert 'form="run-now-form"' in body and 'id="run-now-form"' in body
    assert "Add some research interests" not in body


def test_empty_discover_without_interests_still_asks_for_them(auth_client, db):
    client, _uid = auth_client

    body = client.get("/papers/?lang=en").get_data(as_text=True)

    assert "Add some research interests" in body
    assert 'data-testid="empty-run-now"' not in body


def test_dashboard_guide_does_not_promise_pubmed(auth_client, db):
    client, uid = auth_client
    add_user_keyword(_user(db, uid), "graph neural networks")

    body = client.get("/?lang=en").get_data(as_text=True)

    assert "(arXiv, Semantic Scholar, PubMed)" not in body
    assert 'data-testid="onboarding-run-now"' in body


def test_source_labels_are_translated_on_cards(auth_client, db):
    client, uid = auth_client
    link = _link(
        db,
        uid,
        source="youtube_reach",
        external_id="yt-onboarding-label-1",
        title="A video about graph neural networks",
    )

    body = client.get(f"/papers/{link.id}?lang=tr").get_data(as_text=True)

    assert "YouTube Videoları" in body
    assert "YouTube Videos" not in body


def test_publication_date_uses_the_locale_month_name(auth_client, db):
    client, uid = auth_client
    link = _link(
        db,
        uid,
        source="openalex",
        external_id="W_ONBOARDING_DATE_1",
        title="Dated paper",
        published_at=datetime(2024, 1, 1, tzinfo=UTC),
    )

    tr = client.get(f"/papers/{link.id}?lang=tr").get_data(as_text=True)
    en = client.get(f"/papers/{link.id}?lang=en").get_data(as_text=True)

    assert "1 Ocak 2024" in tr
    assert "January" not in tr
    assert "1 January 2024" in en
