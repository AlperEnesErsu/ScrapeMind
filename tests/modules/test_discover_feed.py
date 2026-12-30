"""Discover feed (/papers/): filters, sort order, pages, and what the page keeps
in its links. The feed used to stop at 100 rows with no way to reach the rest."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.core.models.user import User
from app.extensions import db as _db
from app.modules.scrape.models import Journal, Paper, UserPaper
from app.modules.scrape.service import feed_filter_options, feed_papers_query

DAY = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def feed(auth_client):
    client, uid = auth_client
    for tbl in ("paper_notes", "user_papers", "papers", "journals"):
        _db.session.execute(text(f"DELETE FROM {tbl}"))
    _db.session.commit()

    def add(title, *, day=0, user_id=uid, **kw):
        link_kw = {
            k: kw.pop(k)
            for k in ("matched_keyword", "seen_at", "is_favorite", "dismissed_at", "created_at")
            if k in kw
        }
        paper = Paper(
            source=kw.pop("source", "arxiv"),
            external_id=title,
            title=title,
            authors=[],
            published_at=DAY + timedelta(days=day),
            **kw,
        )
        _db.session.add(paper)
        _db.session.flush()
        link = UserPaper(user_id=user_id, paper_id=paper.id, **link_kw)
        _db.session.add(link)
        _db.session.commit()
        return link

    return client, _db.session.get(User, uid), add


def _titles(user, **kw):
    return [r.paper.title for r in feed_papers_query(user, **kw).all()]


def _shown(body):
    return re.findall(r'class="paper-card__title"[^>]*>\s*(.+?)\s*</a>', body)


def test_filters_narrow_the_feed_and_combine(feed):
    _, user, add = feed
    add("a", source="arxiv", matched_keyword="graphs", seen_at=DAY)
    add("b", source="pubmed", matched_keyword="graphs")
    add("c", source="web_reach", kind="news", matched_keyword="imaging")

    assert _titles(user, source="pubmed") == ["b"]
    assert set(_titles(user, keyword="graphs")) == {"a", "b"}
    assert _titles(user, kind="news") == ["c"]
    assert set(_titles(user, unseen=True)) == {"b", "c"}
    assert _titles(user, keyword="graphs", unseen=True) == ["b"]


def test_the_paper_kind_means_rows_without_a_kind(feed):
    """Academic papers carry `kind = NULL`; "paper" has to find them."""
    _, user, add = feed
    add("academic")
    add("clip", kind="video")
    assert _titles(user, kind="paper") == ["academic"]


def test_quartile_filter(feed):
    _, user, add = feed
    _db.session.add(Journal(issn_l="1111-1111", title="Top", sjr_quartile="Q1"))
    _db.session.commit()
    add("ranked", issn_l="1111-1111")
    add("unranked")
    assert _titles(user, quartile="Q1") == ["ranked"]


def test_sort_orders(feed):
    _, user, add = feed
    add("old-cited", day=0, cited_by_count=90, created_at=DAY + timedelta(days=5))
    add("new-uncited", day=9, cited_by_count=None, created_at=DAY + timedelta(days=1))
    add("mid", day=4, cited_by_count=3, created_at=DAY + timedelta(days=9))

    assert _titles(user) == ["new-uncited", "mid", "old-cited"]
    assert _titles(user, sort="added") == ["mid", "old-cited", "new-uncited"]
    # An unknown citation count is not a high one.
    assert _titles(user, sort="cited") == ["old-cited", "mid", "new-uncited"]


def test_equal_dates_page_without_repeats_or_gaps(feed):
    """Same publish date and same created_at: only a unique tie-breaker keeps a
    row from appearing on two pages and another on none."""
    client, _, add = feed
    for i in range(60):
        add(f"same-{i:02d}", created_at=DAY)
    seen = []
    for page in (1, 2, 3):
        seen += _shown(client.get(f"/papers/?page={page}").get_data(as_text=True))
    assert len(seen) == 60
    assert len(set(seen)) == 60


def test_every_row_is_reachable_past_the_old_limit(feed):
    client, user, add = feed
    links = [UserPaper(user_id=user.id, paper=_bulk_paper(i)) for i in range(105)]
    _db.session.add_all(links)
    _db.session.commit()

    first = client.get("/papers/").get_data(as_text=True)
    assert len(_shown(first)) == 25
    assert "105" in first
    assert "page=5" in first
    assert len(_shown(client.get("/papers/?page=5").get_data(as_text=True))) == 5


def _bulk_paper(i):
    return Paper(
        source="arxiv",
        external_id=f"bulk-{i}",
        title=f"bulk {i}",
        authors=[],
        published_at=DAY + timedelta(days=i),
    )


def test_a_page_past_the_end_shows_the_last_one(feed):
    """Hiding the last page's cards must not leave the reader on a blank page."""
    client, _, add = feed
    add("only")
    assert _shown(client.get("/papers/?page=9").get_data(as_text=True)) == ["only"]


def test_page_links_keep_the_filters(feed):
    client, _, add = feed
    for i in range(30):
        add(f"n{i}", source="pubmed", matched_keyword="graphs")
    add("other")
    body = client.get("/papers/?source=pubmed&keyword=graphs&sort=added").get_data(as_text=True)
    href = re.search(r'href="([^"]*page=2[^"]*)"', body).group(1)
    for part in ("source=pubmed", "keyword=graphs", "sort=added"):
        assert part in href


def test_view_tabs_keep_the_filters(feed):
    client, _, add = feed
    add("x", source="pubmed", is_favorite=True)
    body = client.get("/papers/?source=pubmed").get_data(as_text=True)
    tab = re.search(r'class="view-tab"\s+href="([^"]*view=favorites[^"]*)"', body).group(1)
    assert "source=pubmed" in tab


def test_the_filter_button_counts_what_is_set(feed):
    client, _, add = feed
    add("x", source="pubmed", matched_keyword="graphs")
    body = client.get("/papers/?source=pubmed&unseen=1").get_data(as_text=True)
    assert re.search(r'data-testid="filter-count"[^>]*>\s*2\s*<', body)
    assert 'data-testid="filter-count"' not in client.get("/papers/").get_data(as_text=True)


def test_an_active_filter_stays_visible_when_nothing_matches(feed):
    """A link to an interest with no papers yet: the select must show the
    filter that emptied the page, and the page must offer the way out."""
    client, _, add = feed
    add("x", matched_keyword="graphs")
    body = client.get("/papers/?keyword=unheard-of").get_data(as_text=True)
    assert re.search(r'<option value="unheard-of"\s+selected', body)
    assert _shown(body) == []
    assert 'data-testid="empty-clear-filters"' in body
    assert 'data-testid="empty-run-now"' not in body


def test_unknown_choices_are_ignored(feed):
    client, _, add = feed
    add("x")
    r = client.get("/papers/?kind=nope&sort=nope&quartile=Q9&page=-3")
    assert r.status_code == 200
    assert _shown(r.get_data(as_text=True)) == ["x"]


def test_filter_options_come_from_the_readers_own_rows(feed, db):
    _, user, add = feed
    add("a", source="pubmed", matched_keyword="graphs")
    add("b", source="web_reach", kind="news", matched_keyword="imaging", dismissed_at=DAY)
    rival = User.query.filter_by(username="feedrival").first()
    if rival is None:
        rival = User(username="feedrival", email="feedrival@example.test", full_name="Rival")
        db.session.add(rival)
        db.session.commit()
    add("c", source="crossref", matched_keyword="secret", user_id=rival.id)

    options = feed_filter_options(user, "discover")
    assert options == {"sources": ["pubmed"], "keywords": ["graphs"], "kinds": ["paper"]}
    hidden = feed_filter_options(user, "dismissed")
    assert hidden == {"sources": ["web_reach"], "keywords": ["imaging"], "kinds": ["news"]}


def test_semantic_results_rank_by_meaning_until_a_sort_is_chosen(feed, monkeypatch):
    from app.modules.scrape import embedding_service

    _, user, add = feed
    near = add("near", day=0)
    far = add("far", day=5)
    model = embedding_service.current_embedding_model()
    near.paper.embedding = [1.0] + [0.0] * 1535
    far.paper.embedding = [1.0, 0.8] + [0.0] * 1534
    near.paper.embedding_model = far.paper.embedding_model = model
    _db.session.commit()
    monkeypatch.setattr(
        embedding_service, "get_embedding", lambda q, user=None: [1.0] + [0.0] * 1535
    )

    assert _titles(user, q="zzz", semantic=True) == ["near", "far"]
    assert _titles(user, q="zzz", semantic=True, sort="published") == ["far", "near"]


def test_the_card_keeps_two_actions_and_folds_the_rest(feed):
    client, _, add = feed
    link = add("x", pdf_url="https://example.test/x.pdf")
    body = client.get("/papers/").get_data(as_text=True)
    actions = body.split('class="paper-card__actions', 1)[1]
    menu = actions.split('class="dropdown-menu', 1)
    assert menu[0].count("<button") == 3  # favourite, hide, more
    assert "https://example.test/x.pdf" in menu[1]
    assert f'id="colmenu-{link.id}"' in menu[1]


def test_toggling_a_source_updates_the_count_on_the_page(feed):
    client, _, _ = feed
    assert 'id="active-source-count"' in client.get("/papers/").get_data(as_text=True)
    body = client.post(
        "/sources/toggle",
        data={"source_name": "arxiv", "enabled": "false"},
        headers={"HX-Request": "true"},
    ).get_data(as_text=True)
    assert re.search(r'id="active-source-count"[^>]*hx-swap-oob="true"', body)


def test_a_sort_order_alone_is_not_a_filter(feed):
    """With no papers at all, "no papers match these filters" would be false."""
    client, _, _ = feed
    body = client.get("/papers/?sort=cited").get_data(as_text=True)
    assert 'data-testid="empty-clear-filters"' not in body


def test_a_hidden_card_offers_undo_not_hide(feed):
    client, _, add = feed
    link = add("x", dismissed_at=DAY)
    body = client.get("/papers/?view=dismissed").get_data(as_text=True)
    assert f"/papers/{link.id}/undismiss" in body
    assert f'/papers/{link.id}/dismiss"' not in body


def test_a_source_switch_posts_what_the_route_needs(feed):
    """Posts exactly what the switch carries, as the browser would."""
    import json

    client, user, _ = feed
    for expected in ("false", "true"):
        body = client.get("/papers/").get_data(as_text=True)
        switch = body[body.index('id="src-arxiv"') :].split(">", 1)[0]
        values = json.loads(re.search(r"hx-vals='([^']+)'", switch).group(1))
        assert values == {"source_name": "arxiv", "enabled": expected}
        r = client.post("/sources/toggle", data=values, headers={"HX-Request": "true"})
        assert r.status_code == 200
