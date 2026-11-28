"""Deterministic Turkish → English reading of a research query (no LLM).

The page must work on a deployment with no AI model, and the motivating query
— "magnezyum bisglisinat" — returned unrelated papers when searched as typed.
"""

from __future__ import annotations

import pytest

from app.modules.scrape.query_translit import loanword_query


@pytest.mark.parametrize(
    ("query", "guess"),
    [
        ("magnezyum bisglisinat", "magnesium bisglycinate"),
        ("kalsiyum sitrat", "calcium citrate"),
        ("glisin", "glycine"),
        ("kreatin monohidrat", "creatine monohydrate"),
        ("laktoz intoleransı", "lactose intolerance"),
        ("magnezyum eksikliği", "magnesium deficiency"),
        ("insülin direnci", "insulin resistance"),
        ("D vitamini eksikliği", "vitamin deficiency"),
    ],
)
def test_reads_turkish_research_terms(query, guess):
    reading = loanword_query(query)
    assert reading is not None
    assert reading.guess == guess
    assert reading.untranslated == []


def test_boolean_query_keeps_the_original_word_beside_each_candidate():
    # A wrong candidate must cost nothing: the original stays in the OR group,
    # and the groups are AND-ed so every word still has to match.
    reading = loanword_query("magnezyum bisglisinat")
    assert reading.boolean == "(magnezyum OR magnesium) AND (bisglisinat OR bisglycinate)"


def test_an_appended_english_ending_is_not_rewritten():
    # "laktoz" -> "lactose", not "lactoce": the s->c shift is for the Turkish
    # stem ("sitrat" -> "citrate"), never for the ending just added.
    assert loanword_query("laktoz").guess == "lactose"


@pytest.mark.parametrize(
    "query",
    [
        "magnesium bisglycinate",
        "protein",
        "combat stress training",  # trips "-at" once, two words unreadable
        "agriculture risk",  # "agri" is a Turkish stem only as a whole word
        "hormonal therapy",
        "",
    ],
)
def test_english_queries_are_left_alone(query):
    assert loanword_query(query) is None


def test_unreadable_words_are_left_out_and_reported():
    reading = loanword_query("magnezyum bisglisinat uyku düzensizliği")
    assert reading is not None
    # AND-ing an untranslated Turkish word would make OpenAlex return nothing.
    assert "düzensizliği" not in reading.boolean
    assert reading.untranslated == ["düzensizliği"]


def test_stopwords_are_dropped():
    reading = loanword_query("magnezyum ve uyku")
    assert reading.boolean == "(magnezyum OR magnesium) AND (uyku OR sleep)"


def test_multiword_english_is_quoted_inside_the_group():
    reading = loanword_query("magnezyum tansiyon")
    assert '"blood pressure"' in reading.boolean
