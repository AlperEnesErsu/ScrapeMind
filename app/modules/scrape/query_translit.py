"""Turkish research queries → English search terms, without an LLM.

Why this exists
---------------
A Turkish search for "magnezyum bisglisinat" finds nothing useful in PubMed or
OpenAlex: both are English corpora. With an LLM configured,
`ai_service.translate_keywords` handles it. Without one, the term used to be
searched as typed, and PubMed simply dropped the word it did not know
("bisglisinat" → `phrasesnotfound`), returning papers about magnesium in
general. NCBI's spell checker was tried and only gets half way
("magnesium bis glisinat"), which matches nothing in either source.

Two cheap, deterministic sources of English cover most of a research query:

* **Loanword spelling shifts.** Turkish scientific vocabulary is mostly
  phonetic borrowing with regular correspondences: `-yum` ↔ `-ium`, `-at` ↔
  `-ate`, `gli` ↔ `gly`, `si` ↔ `ci`, intervocalic `z` ↔ `s`. Applying them
  gives a *candidate*, and some candidates are wrong ("potasyum" →
  "potasium", not "potassium").
* **A small stem lexicon** of the native words research queries are built
  from ("eksikliği" → deficiency, "etkisi" → effect). Matched on the stem, so
  Turkish case endings do not need listing.

Wrong candidates are tolerable because of how they are used: each word
becomes an OR group of its original form and its candidates, and the groups
are AND-ed (`(magnezyum OR magnesium) AND (bisglisinat OR bisglycinate)`). A
wrong candidate is almost always a non-word, and a non-word matches nothing.
A word neither mechanism can read is *left out* of the boolean query — AND-ing
an untranslated Turkish word would make OpenAlex return nothing — and is
reported back so the page can ask the user for its English form.

Pure functions, no I/O — unit-testable without the app.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

#: Turkish-specific letters folded to their closest ASCII form.
_FOLD = str.maketrans({"ç": "c", "ş": "s", "ğ": "g", "ı": "i", "ö": "o", "ü": "u", "â": "a"})

#: Words that carry no search signal.
_STOPWORDS = {
    "ve", "veya", "ile", "icin", "bir", "bu", "su", "olan", "nedir", "ne", "mi",
    "nasil", "hakkinda", "uzerine", "the", "and", "or", "of", "for", "in", "on",
}  # fmt: skip

#: Folded Turkish stem → English. Matched with `startswith`, so "etkisi",
#: "etkileri" and "etkinligi" all hit "etki". A stem that is also the start
#: of an English word ("agri" → agriculture, "hormon" → hormonal) is matched
#: exactly instead (see `_EXACT`), as are stems short enough to swallow
#: unrelated words. Kept to the nouns research queries are actually built from;
#: anything rarer is the LLM's job, or the user's edit.
_STEMS: dict[str, str] = {
    "eksiklik": "deficiency", "eksiklig": "deficiency", "yetersizl": "deficiency",
    "direnc": "resistance", "takviye": "supplementation", "tedavi": "treatment",
    "etki": "effect", "hastalik": "disease", "hastalig": "disease",
    "kanser": "cancer", "uyku": "sleep", "kaygi": "anxiety", "depresyon": "depression",
    "kemik": "bone", "beyin": "brain", "bobrek": "kidney",
    "karaciger": "liver", "diyabet": "diabetes", "gebelik": "pregnancy",
    "hamile": "pregnancy", "cocuk": "children", "yasli": "elderly",
    "emilim": "absorption", "biyoyararlanim": "bioavailability",
    "calisma": "study", "derleme": "review", "meta-analiz": "meta-analysis",
    "kronik": "chronic", "inflamasyon": "inflammation", "enflamasyon": "inflammation",
    "oksidatif": "oxidative", "obezite": "obesity", "vitamin": "vitamin",
    "egzersiz": "exercise", "performans": "performance",
    "bagisiklik": "immunity", "bagirsak": "gut", "migren": "migraine",
    "tansiyon": "blood pressure", "kolesterol": "cholesterol", "potasyum": "potassium",
    "sodyum": "sodium", "demir": "iron", "cinko": "zinc", "bakir": "copper",
    "kafein": "caffeine", "insulin": "insulin", "intolerans": "intolerance",
    "kalite": "quality", "seviye": "level", "duzey": "level", "tani": "diagnosis",
    "onlem": "prevention", "guvenlik": "safety", "sentez": "synthesis",
}  # fmt: skip
_EXACT: dict[str, str] = {
    "kas": "muscle", "kasi": "muscle", "kaslar": "muscle", "kalp": "heart", "kan": "blood",
    "yag": "fat", "yan": "side", "agri": "pain", "agrisi": "pain", "stres": "stress",
    "stresi": "stress", "hormon": "hormone", "hormonu": "hormone", "doz": "dose", "dozu": "dose",
}  # fmt: skip

#: Ending rewrites, checked in order; at most one applies. `min_len` keeps
#: short native words out ("kat" is not "kate").
_SUFFIXES: tuple[tuple[str, str, int], ...] = (
    ("iyum", "ium", 6),  # kalsiyum → calcium
    ("yum", "ium", 5),  # magnezyum → magnesium
    ("siyon", "sion", 7),  # süspansiyon → suspension
    ("syon", "tion", 6),  # formülasyon → formulation
    ("loji", "logy", 6),
    ("oz", "ose", 5),  # laktoz → lactose
    ("at", "ate", 5),  # sitrat → citrate
    ("ik", "ic", 5),  # klinik → clinic
    ("in", "ine", 5),  # glisin → glycine, kreatin → creatine
)

#: Prefix rewrites for Greek-derived medical vocabulary.
_PREFIXES: tuple[tuple[str, str], ...] = (
    ("hiper", "hyper"),
    ("hipo", "hypo"),
    ("hidro", "hydro"),
    ("fizyo", "physio"),
    ("fito", "phyto"),
)

_VOWELS = "aeiouy"
_WORD = re.compile(r"[\w-]+", flags=re.UNICODE)


def _lexicon(folded: str) -> str | None:
    if folded in _EXACT:
        return _EXACT[folded]
    for stem, en in _STEMS.items():
        if folded.startswith(stem):
            return en
    return None


def _rewrite_stem(stem: str) -> str:
    """Inner spelling shifts, applied to the Turkish part of a word only —
    never to an English ending just appended ("lactose" must not become
    "lactoce")."""
    stem = stem.replace("gli", "gly").replace("hidr", "hydr")
    stem = stem.replace("k", "c")
    return stem


def _anglicize(word: str) -> str | None:
    """English-spelling candidate for one folded word, or None when no
    loanword pattern matched.

    The inner shifts only run on words that matched an ending or prefix rule:
    a loanword announces itself by its ending, and applied to every word they
    would rewrite native Turkish too.
    """
    head, stem, tail = "", word, ""
    for tr, en in _PREFIXES:
        if stem.startswith(tr):
            head, stem = en, stem[len(tr) :]
            break
    for tr, en, min_len in _SUFFIXES:
        if len(word) >= min_len and stem.endswith(tr):
            # "-in" alone is too weak a signal ("protein", "insulin" are
            # already English); accept it only with another loanword marker.
            if tr == "in" and not re.search(r"gli|k|si", stem):
                break
            # "-lik"/"-luk" is the native abstract-noun suffix ("sağlık").
            if tr == "ik" and stem.endswith(("lik", "luk")):
                break
            stem, tail = stem[: -len(tr)], en
            break
    if not head and not tail:
        return None
    stem = _rewrite_stem(stem)
    # `s` before i/e becomes `c` ("sitrat" → "citrate", "kalsiyum" →
    # "calcium") — looking ahead into the English ending is fine, rewriting it
    # is not, so only stem positions are touched.
    joined = stem + tail
    chars = list(joined)
    for i in range(len(stem)):
        if chars[i] == "s" and i + 1 < len(chars) and chars[i + 1] in "ie":
            chars[i] = "c"
    out = head + "".join(chars)
    out = re.sub(rf"(?<=[{_VOWELS}])z(?=[{_VOWELS}])", "s", out)
    return out if out != word else None


@dataclass(frozen=True)
class LoanwordQuery:
    """Result of reading a query with the deterministic rules.

    `boolean` goes to the sources; `guess` is the readable English wording
    shown in the editable box; `untranslated` lists the words left out.
    """

    boolean: str
    guess: str
    untranslated: list[str] = field(default_factory=list)


def loanword_query(query: str) -> LoanwordQuery | None:
    """Read `query` with the rules above, or None when no word could be read
    (nothing to gain over searching it as typed — which is also what an
    English query gets)."""
    groups: list[str] = []
    guess: list[str] = []
    untranslated: list[str] = []
    translated = 0
    for raw in _WORD.findall((query or "").lower()):
        folded = raw.translate(_FOLD)
        if folded in _STOPWORDS or len(folded) < 2:
            continue
        english = _lexicon(folded) or _anglicize(folded)
        if english == folded:
            # Same word in both languages ("vitamin"): searchable as is, but
            # no evidence the query is Turkish.
            groups.append(folded)
            guess.append(folded)
        elif english:
            translated += 1
            alternatives = list(dict.fromkeys([raw, folded, english]))
            quoted = [f'"{a}"' if " " in a else a for a in alternatives]
            groups.append("(" + " OR ".join(quoted) + ")")
            guess.append(english)
        else:
            untranslated.append(raw)
            guess.append(raw)
    # Nothing read, or most of the query unreadable: that is what an English
    # query looks like to these rules ("combat stress training" only trips
    # "-at"), and dropping its other words would be worse than searching it
    # as typed.
    if not translated or len(untranslated) > translated:
        return None
    return LoanwordQuery(
        boolean=" AND ".join(groups), guess=" ".join(guess), untranslated=untranslated
    )
