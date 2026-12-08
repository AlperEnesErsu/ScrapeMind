"""On-demand topic search: the topbar search's Enter page.

Two properties carry the weight here. Searching **persists nothing** — only
"add to library" writes, and it writes what the server fetched from the
source, never what the browser sent. And the page answers a Turkish query
with no AI model configured.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.modules.scrape import ai_service
from app.modules.scrape.models import Paper, UserPaper
from app.modules.scrape.service import live_search as live
from app.modules.scrape.sources.payload import PaperPayload

_TEST_IDS = ("W990000001", "W990000002", "99000001", "99000002")


def _payload(
    source="openalex",
    external_id="W990000001",
    title="Effect of magnesium bisglycinate on sleep",
    doi="10.9999/example.1",
    abstract=None,
    **extra,
):
    return PaperPayload(
        source=source,
        external_id=external_id,
        title=title,
        abstract=abstract,
        authors=["Jane Smith", "Ali Yılmaz"],
        url=f"https://example.test/{source}/{external_id}",
        pdf_url=None,
        published_at=datetime(2024, 3, 1, tzinfo=UTC),
        categories=[],
        doi=doi,
        **extra,
    )


@pytest.fixture
def clean_papers(db):
    yield
    db.session.rollback()
    db.session.execute(
        text(
            "DELETE FROM user_papers WHERE paper_id IN (SELECT id FROM papers WHERE external_id = ANY(:ids))"
        ),
        {"ids": list(_TEST_IDS)},
    )
    db.session.execute(
        text("DELETE FROM papers WHERE external_id = ANY(:ids)"), {"ids": list(_TEST_IDS)}
    )
    db.session.commit()


@pytest.fixture
def no_llm(monkeypatch):
    monkeypatch.setattr(ai_service, "is_ai_enabled", lambda user=None: False)


def _fake_sources(monkeypatch, *, openalex=None, pubmed=None, calls=None):
    """Install fake adapters where the service reads them."""
    calls = calls if calls is not None else []

    def _search(name, result):
        def search(query, *, max_results=25, **kwargs):
            calls.append((name, query, kwargs))
            if isinstance(result, Exception):
                raise result
            return list(result)

        return search

    sources = {}
    if openalex is not None:
        sources["openalex"] = SimpleNamespace(
            search=_search("openalex", openalex),
            fetch_by_id=lambda wid: (
                next((p for p in openalex if p.external_id == wid), None)
                if not isinstance(openalex, Exception)
                else None
            ),
        )
    if pubmed is not None:
        sources["pubmed"] = SimpleNamespace(
            search=_search("pubmed", pubmed),
            fetch_by_pmid=lambda pmid: (
                next((p for p in pubmed if p.external_id == pmid), None)
                if not isinstance(pubmed, Exception)
                else None
            ),
        )
    monkeypatch.setattr(live, "live_sources", lambda: sources)
    monkeypatch.setattr("app.modules.scrape.service.live_sources", lambda: sources)
    return calls


# ----------------------------------------------------------------------------
# read_query
# ----------------------------------------------------------------------------


def test_the_motivating_query_reads_without_an_llm(app, db, no_llm):
    reading = live.read_query("magnezyum bisglisinat")
    assert reading.method == "rules"
    assert reading.english == "magnesium bisglycinate"
    assert "bisglycinate" in reading.sent and "magnesium" in reading.sent


def test_english_is_searched_as_typed(app, db, no_llm):
    reading = live.read_query("magnesium bisglycinate")
    assert reading.method == "as_typed"
    assert reading.sent == "magnesium bisglycinate"


def test_the_users_own_wording_wins(app, db, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("no translation when the user wrote the English")

    monkeypatch.setattr(ai_service, "translate_keywords", boom)
    reading = live.read_query("magnezyum", english="magnesium glycinate")
    assert (reading.method, reading.sent) == ("edited", "magnesium glycinate")


def test_the_llm_is_used_when_configured(app, db, monkeypatch):
    monkeypatch.setattr(ai_service, "is_ai_enabled", lambda user=None: True)
    monkeypatch.setattr(
        ai_service,
        "translate_keywords",
        lambda terms, user=None: {terms[0]: {"en": "magnesium bisglycinate", "variants": []}},
    )
    reading = live.read_query("magnezyum bisglisinat")
    assert (reading.method, reading.sent) == ("llm", "magnesium bisglycinate")


def test_a_failing_llm_falls_back_to_the_rules(app, db, monkeypatch):
    monkeypatch.setattr(ai_service, "is_ai_enabled", lambda user=None: True)

    def boom(*a, **k):
        raise RuntimeError("provider down")

    monkeypatch.setattr(ai_service, "translate_keywords", boom)
    assert live.read_query("magnezyum bisglisinat").method == "rules"


def test_a_followed_interests_stored_translation_is_reused(app, db, no_llm):
    from app.modules.academic.models import Keyword

    kw = Keyword(value="canlı arama deneme terimi", value_en="live search test term")
    db.session.add(kw)
    db.session.commit()
    try:
        reading = live.read_query("Canlı Arama Deneme Terimi")
        assert (reading.method, reading.sent) == ("stored", "live search test term")
    finally:
        db.session.delete(kw)
        db.session.commit()


def test_the_query_is_capped(app, db, no_llm):
    assert len(live.read_query("x" * 1000).original) == live.MAX_QUERY_LEN


# ----------------------------------------------------------------------------
# merge + search
# ----------------------------------------------------------------------------


def test_merge_folds_a_doi_duplicate_and_fills_its_gaps():
    oa = _payload(oa_status="gold", oa_url="https://example.test/oa.pdf", cited_by_count=7)
    pm = _payload(source="pubmed", external_id="99000001", abstract="An abstract only PubMed had.")
    merged = live.merge_results([[oa], [pm]])
    assert len(merged) == 1
    r = merged[0]
    assert r.key == ("openalex", "W990000001")
    assert r.sources == ["openalex", "pubmed"]
    assert r.payload.abstract == "An abstract only PubMed had."
    assert r.payload.oa_url == "https://example.test/oa.pdf"
    assert r.urls["pubmed"].endswith("/pubmed/99000001")


def test_merge_matches_a_doi_less_duplicate_by_title():
    oa = _payload(title="Magnesium: a review.")
    pm = _payload(source="pubmed", external_id="99000001", title="Magnesium - A Review", doi=None)
    assert len(live.merge_results([[oa], [pm]])) == 1


def test_merge_interleaves_by_rank():
    a = [
        _payload(external_id="W990000001", title="A1", doi=None),
        _payload(external_id="W990000002", title="A2", doi=None),
    ]
    b = [_payload(source="pubmed", external_id="99000001", title="B1", doi=None)]
    titles = [r.payload.title for r in live.merge_results([a, b])]
    assert titles == ["A1", "B1", "A2"]


def test_search_persists_nothing_and_asks_pubmed_for_relevance(app, db, monkeypatch):
    calls = _fake_sources(
        monkeypatch,
        openalex=[_payload()],
        pubmed=[_payload(source="pubmed", external_id="99000001", doi=None, title="Other")],
    )
    before = Paper.query.count()
    results, per_source = live.search_topic_live("magnesium bisglycinate")
    assert Paper.query.count() == before
    assert per_source == {"openalex": 1, "pubmed": 1}
    assert len(results) == 2
    assert ("pubmed", "magnesium bisglycinate", {"sort": "relevance"}) in calls


def test_a_failing_source_keeps_the_others_results(app, db, monkeypatch):
    _fake_sources(
        monkeypatch,
        openalex=RuntimeError("down"),
        pubmed=[_payload(source="pubmed", external_id="99000001")],
    )
    results, per_source = live.search_topic_live("magnesium")
    assert per_source == {"openalex": -1, "pubmed": 1}
    assert [r.key for r in results] == [("pubmed", "99000001")]


def test_live_sources_never_includes_arxiv(app, monkeypatch):
    monkeypatch.delenv("SCRAPE_SOURCES", raising=False)
    names = list(live.live_sources())
    assert "arxiv" not in names
    assert set(names) <= set(live.LIVE_SOURCES)


# ----------------------------------------------------------------------------
# routes
# ----------------------------------------------------------------------------


def test_search_requires_login(client):
    resp = client.get("/papers/search?q=magnesium")
    assert resp.status_code in (302, 401)


def test_page_renders_at_once_and_defers_the_live_half(auth_client, monkeypatch):
    client, _uid = auth_client
    calls = _fake_sources(monkeypatch, openalex=[_payload()])
    resp = client.get("/papers/search?q=magnezyum+bisglisinat")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "/papers/search/results?q=magnezyum+bisglisinat" in html
    assert calls == []  # the sources are only asked by the results request


def test_topbar_search_submits_to_the_search_page(auth_client):
    client, _uid = auth_client
    html = client.get("/papers/search").get_data(as_text=True)
    assert 'action="/papers/search"' in html
    assert 'role="search"' in html


def test_results_show_the_reading_and_reading_links(auth_client, monkeypatch, no_llm):
    client, _uid = auth_client
    oa = _payload(
        oa_status="gold", oa_url="https://example.test/oa.pdf", abstract="Sleep quality improved."
    )
    pm = _payload(source="pubmed", external_id="99000001")
    calls = _fake_sources(monkeypatch, openalex=[oa], pubmed=[pm])
    resp = client.get(
        "/papers/search/results?q=magnezyum+bisglisinat", headers={"HX-Request": "true"}
    )
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'value="magnesium bisglycinate"' in html  # editable English wording
    assert "Effect of magnesium bisglycinate on sleep" in html
    assert "https://example.test/oa.pdf" in html  # open-access full text
    assert "https://doi.org/10.9999/example.1" in html  # publisher page
    assert "https://example.test/pubmed/99000001" in html  # PubMed record
    assert "bisglycinate" in calls[0][1]


def test_a_non_web_link_from_a_source_is_not_rendered(auth_client, monkeypatch, no_llm):
    client, _uid = auth_client
    bad = _payload(oa_status="gold", oa_url="javascript:alert(1)", doi=None)
    _fake_sources(monkeypatch, openalex=[bad])
    html = client.get("/papers/search/results?q=magnesium").get_data(as_text=True)
    assert "javascript:" not in html


def test_edited_english_is_what_the_sources_receive(auth_client, monkeypatch):
    client, _uid = auth_client
    calls = _fake_sources(monkeypatch, openalex=[])
    client.get("/papers/search/results?q=magnezyum&en=magnesium+glycinate")
    assert calls[0][1] == "magnesium glycinate"


def test_add_fetches_from_the_source_and_links_the_paper(
    auth_client, monkeypatch, clean_papers, db
):
    client, uid = auth_client
    monkeypatch.setattr("app.modules.scrape.embedding_service.needs_embedding", lambda paper: False)
    _fake_sources(monkeypatch, openalex=[_payload(abstract="From the source.")])
    resp = client.post(
        "/papers/search/add",
        data={"source": "openalex", "external_id": "W990000001", "title": "Forged title"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200
    paper = Paper.query.filter_by(source="openalex", external_id="W990000001").one()
    # The browser's "title" was ignored: the row is what the source returned.
    assert paper.title == "Effect of magnesium bisglycinate on sleep"
    link = UserPaper.query.filter_by(user_id=uid, paper_id=paper.id).one()
    assert f"/papers/{link.id}" in resp.get_data(as_text=True)

    # Idempotent, and the results now say the paper is already there.
    client.post("/papers/search/add", data={"source": "openalex", "external_id": "W990000001"})
    assert UserPaper.query.filter_by(user_id=uid, paper_id=paper.id).count() == 1
    html = client.get("/papers/search/results?q=magnesium").get_data(as_text=True)
    assert f"/papers/{link.id}" in html


def test_add_undismisses_a_hidden_paper(auth_client, monkeypatch, clean_papers, db):
    client, uid = auth_client
    monkeypatch.setattr("app.modules.scrape.embedding_service.needs_embedding", lambda paper: False)
    _fake_sources(monkeypatch, openalex=[_payload()])
    client.post("/papers/search/add", data={"source": "openalex", "external_id": "W990000001"})
    link = UserPaper.query.filter_by(user_id=uid).one()
    link.dismissed_at = datetime.now(UTC)
    db.session.commit()
    client.post("/papers/search/add", data={"source": "openalex", "external_id": "W990000001"})
    db.session.refresh(link)
    assert link.dismissed_at is None


def test_add_refuses_a_source_outside_the_live_set(auth_client, monkeypatch):
    client, _uid = auth_client
    _fake_sources(monkeypatch, openalex=[_payload()])
    before = Paper.query.count()
    resp = client.post("/papers/search/add", data={"source": "arxiv", "external_id": "2401.00001"})
    assert resp.status_code == 404
    htmx = client.post(
        "/papers/search/add",
        data={"source": "arxiv", "external_id": "2401.00001"},
        headers={"HX-Request": "true"},
    )
    assert htmx.status_code == 200
    assert 'class="small text-danger live-add"' in htmx.get_data(as_text=True)
    assert Paper.query.count() == before


def test_add_requires_both_fields(auth_client):
    client, _uid = auth_client
    assert client.post("/papers/search/add", data={"source": "openalex"}).status_code == 400


def test_quick_search_offers_the_search_page(auth_client):
    client, _uid = auth_client
    html = client.get("/search?q=zzzz-nothing-matches").get_data(as_text=True)
    assert "/papers/search?q=zzzz-nothing-matches" in html


# ----------------------------------------------------------------------------
# Authors — a name in the search box reaches that researcher's papers
# ----------------------------------------------------------------------------

_AUTHOR = {
    "id": "A5000000001",
    "name": "Gülşen Eryiğit",
    "orcid": "0000-0003-4607-7305",
    "institution": "Istanbul Technical University",
    "works_count": 122,
    "cited_by_count": 5593,
    "topics": ["Natural Language Processing Techniques"],
}


@pytest.mark.parametrize(
    ("query", "name", "expected"),
    [
        ("Gülşen Eryiğit", "Gülşen Eryiğit", True),
        ("gulsen eryigit", "Gülşen Eryiğit", True),  # no Turkish keyboard
        ("A. C. Cem Say", "A. C. Cem Say", True),
        ("Cem Say", "Ahmet Celal Cem Say", True),
        ("A C Say", "Ahmet Celal Cem Say", True),  # initials
        ("Yann LeCun", "Laurent Alain Najman", False),  # a co-author OpenAlex also returns
        ("Yann LeCun", "LeCunYann", False),
        ("graph neural networks", "Graham Neubig", False),  # a topic, not a name
        ("A. B.", "Ali Bulut", False),  # initials alone name nobody
    ],
)
def test_name_matches(query, name, expected):
    assert live.name_matches(query, name) is expected


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Gülşen Eryiğit", True),
        ("A. C. Cem Say", True),
        ("sepsis", False),
        ("COVID-19 vaccine", False),
        ("one two three four five six", False),
    ],
)
def test_could_be_a_name(query, expected):
    assert live.could_be_a_name(query) is expected


def test_authors_for_query_keeps_only_the_name_typed(app, monkeypatch):
    from app.modules.scrape.sources import openalex_source as oa

    _fake_sources(monkeypatch, openalex=[])
    coauthor = {**_AUTHOR, "id": "A5000000002", "name": "Someone Else"}
    monkeypatch.setattr(oa, "search_authors", lambda name, limit=10: [coauthor, _AUTHOR])
    assert [a["id"] for a in live.authors_for_query("gulsen eryigit")] == ["A5000000001"]


def test_authors_for_query_asks_nothing_for_a_topic_or_without_openalex(app, monkeypatch):
    from app.modules.scrape.sources import openalex_source as oa

    def boom(*a, **k):
        raise AssertionError("no author lookup expected")

    monkeypatch.setattr(oa, "search_authors", boom)
    _fake_sources(monkeypatch, openalex=[])
    assert live.authors_for_query("sepsis") == []
    _fake_sources(monkeypatch, pubmed=[])
    assert live.authors_for_query("Gülşen Eryiğit") == []


def test_a_failed_author_lookup_is_not_an_error(app, monkeypatch):
    from app.modules.scrape.sources import openalex_source as oa

    def boom(*a, **k):
        raise ConnectionError("down")

    monkeypatch.setattr(oa, "search_authors", boom)
    _fake_sources(monkeypatch, openalex=[])
    assert live.authors_for_query("Gülşen Eryiğit") == []


def test_search_page_loads_the_author_slot(auth_client, monkeypatch):
    client, _uid = auth_client
    _fake_sources(monkeypatch, openalex=[])
    html = client.get("/papers/search?q=G%C3%BCl%C5%9Fen+Eryi%C4%9Fit").get_data(as_text=True)
    assert "/papers/search/authors?q=" in html


def test_author_fragment_links_to_the_author_page(auth_client, monkeypatch):
    from app.modules.scrape.sources import openalex_source as oa

    client, _uid = auth_client
    _fake_sources(monkeypatch, openalex=[])
    monkeypatch.setattr(oa, "search_authors", lambda name, limit=10: [_AUTHOR])
    html = client.get("/papers/search/authors?q=gulsen+eryigit").get_data(as_text=True)
    assert "/papers/search/author/A5000000001" in html
    assert "Istanbul Technical University" in html
    # A topic renders nothing at all — the page looks as it did.
    assert client.get("/papers/search/authors?q=sepsis").get_data(as_text=True).strip() == ""


def _fake_author(monkeypatch, works, *, calls=None):
    from app.modules.scrape.sources import openalex_source as oa

    calls = calls if calls is not None else []
    monkeypatch.setattr(
        oa, "fetch_author", lambda value: dict(_AUTHOR) if value == _AUTHOR["id"] else None
    )

    def fake_works(aid, *, since=None, max_results=25, sort="recent"):
        calls.append({"aid": aid, "since": since, "sort": sort})
        return list(works)

    monkeypatch.setattr(oa, "works_by_author", fake_works)
    return calls


def test_author_page_lists_their_works_live(auth_client, monkeypatch):
    client, _uid = auth_client
    _fake_sources(monkeypatch, openalex=[])
    calls = _fake_author(monkeypatch, [_payload()])
    before = Paper.query.count()
    resp = client.get("/papers/search/author/A5000000001?sort=cited")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Gülşen Eryiğit" in html
    assert "Effect of magnesium bisglycinate on sleep" in html
    assert 'name="external_id" value="W990000001"' in html  # addable
    assert calls == [{"aid": "A5000000001", "since": None, "sort": "cited"}]
    assert Paper.query.count() == before  # reading persists nothing


def test_author_page_refuses_a_malformed_or_unknown_id(auth_client, monkeypatch):
    client, _uid = auth_client
    _fake_author(monkeypatch, [])
    assert client.get("/papers/search/author/W123").status_code == 404
    assert client.get("/papers/search/author/A5000000999").status_code == 404


def test_author_page_says_when_openalex_is_down(auth_client, monkeypatch):
    from app.modules.scrape.sources import openalex_source as oa

    client, _uid = auth_client

    def boom(value):
        raise ConnectionError("down")

    monkeypatch.setattr(oa, "fetch_author", boom)
    resp = client.get("/papers/search/author/A5000000001")
    assert resp.status_code == 200
    assert 'class="alert alert-warning"' in resp.get_data(as_text=True)


def test_following_from_the_author_page_imports_their_papers(
    auth_client, monkeypatch, clean_papers, db
):
    from app.modules.scrape.models import UserAuthor

    client, uid = auth_client
    monkeypatch.setattr("app.modules.scrape.embedding_service.needs_embedding", lambda paper: False)
    _fake_sources(monkeypatch, openalex=[])
    calls = _fake_author(monkeypatch, [_payload()])
    resp = client.post("/papers/search/author/A5000000001/follow")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/papers/search/author/A5000000001?sort=recent")

    row = UserAuthor.query.filter_by(user_id=uid).one()
    assert (row.openalex_id, row.active) == ("A5000000001", True)
    assert calls[-1]["since"] is None  # the backfill: no high-water mark yet
    paper = Paper.query.filter_by(source="openalex", external_id="W990000001").one()
    assert UserPaper.query.filter_by(user_id=uid, paper_id=paper.id).count() == 1

    # The page now says so instead of offering a second follow.
    html = client.get("/papers/search/author/A5000000001").get_data(as_text=True)
    assert "/papers/search/author/A5000000001/follow" not in html


def test_templates_render_without_a_request(app):
    # Digests and emails render in the worker: the context processor that
    # feeds the topbar must not call url_for there.
    from flask import render_template_string

    with app.app_context():
        assert render_template_string("{{ search_page_url is none }}") == "True"
