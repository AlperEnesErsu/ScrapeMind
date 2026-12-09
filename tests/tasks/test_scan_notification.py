"""The "scan finished" notification text (`scrape_tasks.scan_notification`).

It used to be a hard-coded Turkish f-string: every user got Turkish, it listed
raw source ids ("youtube_reach") including the ones that found nothing, and it
never mentioned the sources that failed (-1 in `res["sources"]`).
"""

from __future__ import annotations

from flask_babel import force_locale

from app.tasks.scrape_tasks import scan_notification


def _text(app, res, locale="en"):
    with app.test_request_context(), force_locale(locale):
        return scan_notification(res)


def test_names_sources_by_label_and_skips_empty_ones(app):
    title, message = _text(
        app,
        {
            "linked": 12,
            "sources": {"arxiv": 7, "openalex": 5, "youtube_reach": 0, "crossref": 0},
        },
    )
    assert title == "Scan complete"
    assert "New papers added to your feed: 12." in message
    assert "Results per source: arXiv 7, OpenAlex 5." in message
    assert "youtube_reach" not in message
    assert "Crossref" not in message


def test_says_which_sources_failed(app):
    _title, message = _text(
        app, {"linked": 3, "sources": {"arxiv": 3, "semantic_scholar": -1, "pubmed": -1}}
    )
    assert "Could not reach Semantic Scholar, PubMed" in message
    assert "next scan" in message


def test_no_new_papers(app):
    _title, message = _text(app, {"linked": 0, "sources": {"arxiv": 0}})
    assert message == "No new papers this time."


def test_unknown_source_falls_back_to_its_id(app):
    _title, message = _text(app, {"linked": 1, "sources": {"mystery": 1}})
    assert "mystery 1" in message


def test_written_in_the_recipients_language(app):
    title, message = _text(app, {"linked": 2, "sources": {"arxiv": 2, "pubmed": -1}}, locale="tr")
    assert title == "Tarama tamamlandı"
    assert "Akışınıza eklenen yeni makale: 2." in message
    assert "ulaşılamadı" in message
