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


# The fifteen-query probe of PR #157 (LLM off): ten Turkish queries went to
# PubMed untranslated and came back empty. Each must now produce an English
# reading with nothing silently dropped.
@pytest.mark.parametrize(
    ("query", "boolean"),
    [
        ("kolajen peptit cilt", "(kolajen OR collagen) AND (peptit OR peptide) AND (cilt OR skin)"),
        ("metformin yaşlanma", "metformin AND (yaşlanma OR yaslanma OR aging)"),
        (
            "bağırsak mikrobiyotası depresyon",
            "(bağırsak OR bagirsak OR gut) AND (mikrobiyotası OR mikrobiyotasi OR microbiota)"
            " AND (depresyon OR depression)",
        ),
        (
            "aralıklı oruç insülin direnci",
            "(aralıklı OR aralikli OR intermittent) AND (oruç OR oruc OR fasting)"
            " AND insulin AND (direnci OR resistance)",
        ),
        ("Alzheimer amiloid beta", "alzheimer AND (amiloid OR amyloid) AND beta"),
        (
            "CRISPR baz düzenleme",
            "crispr AND (baz OR base) AND (düzenleme OR duzenleme OR editing)",
        ),
        (
            "perovskit güneş hücresi",
            "(perovskit OR perovskite) AND (güneş OR gunes OR solar) AND (hücresi OR hucresi OR cell)",
        ),
        (
            "grafen süperkapasitör",
            "(grafen OR graphene) AND (süperkapasitör OR superkapasitor OR supercapacitor)",
        ),
        ("mikroplastik deniz", "(mikroplastik OR microplastic) AND (deniz OR marine)"),
        (
            "kuantum hata düzeltme",
            "(kuantum OR quantum) AND (hata OR error) AND (düzeltme OR duzeltme OR correction)",
        ),
        (
            "toprak organik karbonu",
            "(toprak OR soil) AND (organik OR organic) AND (karbonu OR carbon)",
        ),
        (
            "deprem erken uyarı",
            "(deprem OR earthquake) AND (erken OR early) AND (uyarı OR uyari OR warning)",
        ),
    ],
)
def test_common_research_queries_read_without_an_llm(query, boolean):
    reading = loanword_query(query)
    assert reading is not None
    assert reading.boolean == boolean
    assert reading.untranslated == []


@pytest.mark.parametrize(
    ("word", "english"),
    [
        ("hücresi", "cell"),  # possessive
        ("karbonu", "carbon"),  # accusative
        ("mikrobiyotası", "microbiota"),
        ("direnci", "resistance"),
        ("peptidi", "peptide"),  # t softens to d before a vowel
        ("genleri", "gene"),  # short word: exact match after the plural ending
        ("verileri", "data"),
        ("hastalığı", "disease"),  # longest stem wins over "hasta"
    ],
)
def test_inflectional_endings_do_not_break_the_lexicon(word, english):
    assert loanword_query(f"{word} kanser").guess.split()[0] == english


def test_a_turkish_query_with_unreadable_words_still_searches_the_readable_part():
    # Turkish letters prove the language, so a query that is mostly
    # unreadable is not mistaken for English and sent as typed.
    reading = loanword_query("ağır metal düzeyleri bölgesel dağılım")
    assert reading is not None
    assert "level" in reading.guess
    assert "ağır" in reading.untranslated


@pytest.mark.parametrize(
    "query",
    [
        "verification protocol",
        "tannin extraction",
        "veritable",
        "protein models",
        "sepsis biomarkers",
        "tip-enhanced Raman",
    ],
)
def test_turkish_stems_do_not_capture_english_words(query):
    assert loanword_query(query) is None


# The real-data probe of 2026-12-08 (LLM off).
@pytest.mark.parametrize(
    ("query", "guess"),
    [
        # "-in" here is the genitive, not a loanword ending: this read as
        # "cepcicine" before.
        ("sepsisin erken tanısı", "sepsis early diagnosis"),
        # "tıbbi" and "segmentasyonu" were dropped, and the results drifted
        # to image classification and food recognition.
        (
            "derin öğrenme ile tıbbi görüntü segmentasyonu",
            "deep learning medical image segmentation",
        ),
        ("yoğun bakım hastanelerde", "intensive care hospital"),
    ],
)
def test_medical_queries_from_the_real_data_probe(query, guess):
    reading = loanword_query(query)
    assert reading is not None
    assert reading.guess == guess
    assert reading.untranslated == []


def test_a_sentence_drops_the_words_that_describe_the_search():
    reading = loanword_query("sepsis tahmini üzerinde çalışıyorum, benzer makaleler arıyorum")
    assert reading is not None
    for word in ("benzer", "arıyorum", "çalışıyorum", "üzerinde"):
        assert word not in reading.boolean
        assert word not in reading.untranslated


def test_the_editable_guess_holds_only_what_was_searched():
    # Resubmitting the box must not search a word the page says it dropped.
    reading = loanword_query("magnezyum bisglisinat uyku düzensizliği")
    assert reading is not None
    assert reading.untranslated == ["düzensizliği"]
    assert "düzensizliği" not in reading.guess
    assert reading.guess == "magnesium bisglycinate sleep"
