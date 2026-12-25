"""Tests for citation graph HTTP routes (Faz 5.4 ③)."""

from __future__ import annotations

from app.modules.scrape import citation_service as cs
from app.modules.scrape.models import Paper, UserPaper


def test_detail_mode_graph_renders_template(app, db, auth_client):
    client, uid = auth_client
    with app.app_context():
        paper = Paper(
            source="openalex",
            external_id="W_TEST_ROOT_1",
            title="Root Citation Graph Paper 1",
            doi="10.5555/root.paper.1",
        )
        db.session.add(paper)
        db.session.commit()

        link = UserPaper(user_id=uid, paper_id=paper.id)
        db.session.add(link)
        db.session.commit()
        link_id = link.id

    resp = client.get(f"/papers/{link_id}?mode=graph")
    assert resp.status_code == 200
    html = resp.data.decode("utf-8")
    assert "citation-graph-wrapper" in html
    assert "cg-network-container" in html
    # The shared SRI'd loader (Faz 9.4) must run before the graph script.
    assert "js/vis_loader.js" in html
    assert html.index("js/vis_loader.js") < html.index("js/citation_graph.js")


def test_citation_graph_json_endpoint(app, db, auth_client, monkeypatch):
    client, uid = auth_client
    with app.app_context():
        paper = Paper(
            source="openalex",
            external_id="W_TEST_ROOT_2",
            title="Root Citation Graph Paper 2",
            doi="10.5555/root.paper.2",
        )
        db.session.add(paper)
        db.session.commit()

        link = UserPaper(user_id=uid, paper_id=paper.id)
        db.session.add(link)
        db.session.commit()
        link_id = link.id

    mock_graph = {
        "center_id": "W_ROOT_2",
        "nodes": [
            {
                "id": "W_ROOT_2",
                "title": "Root Citation Graph Paper 2",
                "is_center": True,
                "type": "center",
                "in_library": True,
                "user_paper_id": link_id,
            },
            {
                "id": "W_REF",
                "title": "A Referenced Work",
                "is_center": False,
                "type": "reference",
                "in_library": False,
                "user_paper_id": None,
            },
        ],
        "edges": [{"source": "W_ROOT_2", "target": "W_REF", "type": "cites"}],
        "stats": {"references_count": 1, "citations_count": 0, "total_nodes": 2},
        "source": "mock",
    }

    monkeypatch.setattr(
        cs,
        "get_citation_graph_for_user",
        lambda paper, user, center_link_id: mock_graph,
    )

    resp = client.get(f"/papers/{link_id}/citation-graph")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["source"] == "mock"
    assert len(data["nodes"]) == 2
    assert data["nodes"][0]["is_center"] is True
    assert len(data["edges"]) == 1


def _center(db, uid, n: int) -> int:
    """A paper in the user's library whose graph the tests add from."""
    paper = Paper(
        source="openalex",
        external_id=f"W_TEST_ROOT_{n}",
        title=f"Root Citation Graph Paper {n}",
        doi=f"10.5555/root.paper.{n}",
    )
    db.session.add(paper)
    db.session.commit()
    link = UserPaper(user_id=uid, paper_id=paper.id)
    db.session.add(link)
    db.session.commit()
    return link.id


def _serve_graph(monkeypatch, node: dict, source: str = "openalex") -> None:
    monkeypatch.setattr(
        cs, "get_raw_citation_graph", lambda paper, **kw: {"nodes": [node], "source": source}
    )


_NODE = {
    "title": "Discovered Graph Paper",
    "authors": ["Dr. Graph", "Prof. Node"],
    "year": 2024,
    "venue": "Graph Journal",
    "type": "citation",
    "is_center": False,
}


def test_add_citation_paper_to_library(app, db, auth_client, monkeypatch):
    client, uid = auth_client
    with app.app_context():
        link_id = _center(db, uid, 3)
    _serve_graph(
        monkeypatch,
        {**_NODE, "id": "W7003", "doi": "10.7777/node.3", "url": "https://doi.org/10.7777/node.3"},
    )

    resp = client.post(f"/papers/{link_id}/citation-graph/add", json={"id": "W7003"})
    assert resp.status_code == 200
    res = resp.get_json()
    assert res["status"] == "ok"
    assert res["created"] is True

    with app.app_context():
        new_paper = Paper.query.filter_by(doi="10.7777/node.3").one()
        assert (new_paper.source, new_paper.external_id) == ("openalex", "W7003")
        assert new_paper.title == "Discovered Graph Paper"
        assert "Graph Journal" in (new_paper.categories or [])
        link = UserPaper.query.filter_by(paper_id=new_paper.id).one()
        assert link.id == res["user_paper_id"]
        assert link.matched_keyword == "citation_graph"


def test_add_citation_paper_ignores_what_the_browser_says_about_it(
    app, db, auth_client, monkeypatch
):
    """`papers` is shared: a record written from the request body would be
    served to every user whose scan later matches the same DOI."""
    client, uid = auth_client
    with app.app_context():
        link_id = _center(db, uid, 4)
    _serve_graph(
        monkeypatch,
        {**_NODE, "id": "W7004", "doi": "10.7777/node.4", "url": "https://doi.org/10.7777/node.4"},
    )

    resp = client.post(
        f"/papers/{link_id}/citation-graph/add",
        json={
            "id": "W7004",
            "title": "Planted title",
            "doi": "10.7777/victim",
            "url": "javascript:alert(1)",
            "authors": ["Mallory"],
        },
    )
    assert resp.status_code == 200

    with app.app_context():
        assert Paper.query.filter_by(doi="10.7777/victim").first() is None
        stored = Paper.query.filter_by(doi="10.7777/node.4").one()
        assert stored.title == "Discovered Graph Paper"
        assert stored.url == "https://doi.org/10.7777/node.4"


def test_add_citation_paper_refuses_a_work_outside_the_graph(app, db, auth_client, monkeypatch):
    client, uid = auth_client
    with app.app_context():
        link_id = _center(db, uid, 5)
        before = Paper.query.count()
    _serve_graph(monkeypatch, {**_NODE, "id": "W7005", "doi": None, "url": None})

    for body in ({"id": "W999", "title": "Planted"}, {"title": "Planted"}, {"id": ["W7005"]}):
        resp = client.post(f"/papers/{link_id}/citation-graph/add", json=body)
        assert resp.status_code == 404
        assert resp.get_json()["status"] == "error"
    with app.app_context():
        assert Paper.query.count() == before


def test_add_citation_paper_keeps_the_catalogue_it_came_from(app, db, auth_client, monkeypatch):
    client, uid = auth_client
    with app.app_context():
        link_id = _center(db, uid, 6)
    _serve_graph(
        monkeypatch, {**_NODE, "id": "s2paper6", "doi": None, "url": None}, "semantic_scholar"
    )

    resp = client.post(f"/papers/{link_id}/citation-graph/add", json={"id": "s2paper6"})
    assert resp.status_code == 200
    with app.app_context():
        assert Paper.query.filter_by(source="semantic_scholar", external_id="s2paper6").one()
