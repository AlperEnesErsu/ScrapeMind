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
    # A query written as a sentence ("... üzerinde çalışıyorum, benzer
    # çalışmalar arıyorum") describes the search, not the topic. AND-ed in,
    # these words would only narrow the results to papers that happen to
    # say "similar".
    "benzer", "ariyorum", "istiyorum", "calisiyorum", "gelistiriyorum", "yapiyorum",
    "uzerinde", "konusunda", "alaninda", "kullanarak", "icinde",
}  # fmt: skip

#: Folded Turkish stem → English. Matched with `startswith`, longest stem
#: first, so "etkisi", "etkileri" and "etkinligi" all hit "etki" and
#: "hastalığı" hits "hastalik" before "hasta". Turkish attaches case and
#: possessive endings to the stem ("mikrobiyotası", "karbonu", "hücresi"),
#: so a prefix match is what makes the endings harmless. A consonant that
#: softens before a vowel gets its own stem ("peptit"/"peptidi" needs
#: "peptid"). A stem that is also the start of an English word ("agri" →
#: agriculture, "hormon" → hormonal) or short enough to swallow unrelated
#: words is matched exactly instead (see `_EXACT`). Kept to the words
#: research queries are actually built from; anything rarer is the LLM's job,
#: or the user's edit.
_STEMS: dict[str, str] = {
    # health and life sciences
    "eksiklik": "deficiency", "eksiklig": "deficiency", "yetersizl": "deficiency",
    "direnc": "resistance", "takviye": "supplementation", "tedavi": "treatment",
    "terapi": "therapy", "etki": "effect", "hastalik": "disease", "hastalig": "disease",
    "hasta": "patient", "kanser": "cancer", "tumor": "tumor", "uyku": "sleep",
    "kaygi": "anxiety", "depresyon": "depression", "kemik": "bone", "beyin": "brain",
    "bobrek": "kidney", "karaciger": "liver", "diyabet": "diabetes", "gebelik": "pregnancy",
    "hamile": "pregnancy", "cocuk": "children", "yasli": "elderly", "yaslanma": "aging",
    "emilim": "absorption", "biyoyararlanim": "bioavailability", "calisma": "study",
    "derleme": "review", "meta-analiz": "meta-analysis", "kronik": "chronic",
    "inflamasyon": "inflammation", "enflamasyon": "inflammation", "oksidatif": "oxidative",
    "obezite": "obesity", "vitamin": "vitamin", "egzersiz": "exercise",
    "performans": "performance", "bagisiklik": "immunity", "bagirsak": "gut",
    "migren": "migraine", "tansiyon": "blood pressure", "kolesterol": "cholesterol",
    "potasyum": "potassium", "sodyum": "sodium", "demir": "iron", "cinko": "zinc",
    "bakir": "copper", "kafein": "caffeine", "insulin": "insulin",
    "intolerans": "intolerance", "kalite": "quality", "seviye": "level", "duzey": "level",
    "onlem": "prevention", "guvenlik": "safety", "sentez": "synthesis",
    "kolajen": "collagen", "kollajen": "collagen", "amiloid": "amyloid", "peptit": "peptide",
    "peptid": "peptide", "cilt": "skin", "cild": "skin", "mikrobiyota": "microbiota",
    "mikrobiyom": "microbiome", "oruc": "fasting", "aralikli": "intermittent",
    "beslenme": "nutrition", "diyet": "diet", "hucre": "cell", "hucresel": "cellular",
    "genetik": "genetic", "duzenleme": "editing", "ilac": "drug", "bakteri": "bacteria",
    "enfeksiyon": "infection", "cerrahi": "surgery", "noron": "neuron", "damar": "vascular",
    "tibbi": "medical", "hastane": "hospital", "yogun": "intensive", "bakim": "care",
    "tahmin": "prediction", "saglik": "health", "saglig": "health", "kayit": "record",
    "erisim": "access", "sepsis": "sepsis",
    "segmentasyon": "segmentation", "siniflandirma": "classification",
    "tespit": "detection",
    # physical sciences and engineering
    "grafen": "graphene", "kuantum": "quantum", "perovskit": "perovskite",
    "superkapasitor": "supercapacitor", "kapasitor": "capacitor", "hata": "error",
    "duzeltme": "correction", "gunes": "solar", "enerji": "energy", "batarya": "battery",
    "yakit": "fuel", "hidrojen": "hydrogen", "malzeme": "material", "polimer": "polymer",
    "katalizor": "catalyst", "kataliz": "catalysis", "manyetik": "magnetic",
    "elektrik": "electric", "yariiletken": "semiconductor", "sicaklik": "temperature",
    "sicaklig": "temperature", "basinc": "pressure", "lazer": "laser",
    "yazilim": "software", "algoritma": "algorithm", "yapay": "artificial",
    "zeka": "intelligence", "ogrenme": "learning", "makine": "machine", "derin": "deep",
    "goruntu": "image", "analiz": "analysis", "istatistik": "statistics",
    # earth and environment
    "toprak": "soil", "organik": "organic", "karbon": "carbon", "deprem": "earthquake",
    "erken": "early", "uyari": "warning", "deniz": "marine", "iklim": "climate",
    "kuraklik": "drought", "kirlilik": "pollution", "kirlilig": "pollution",
    "orman": "forest", "tarim": "agriculture", "bitki": "plant",
}  # fmt: skip
_STEMS_LONGEST_FIRST = sorted(_STEMS.items(), key=lambda kv: len(kv[0]), reverse=True)

#: Matched after stripping one inflectional ending (see `_bare_forms`).
_EXACT: dict[str, str] = {
    "kas": "muscle", "kalp": "heart", "kan": "blood", "yag": "fat", "yan": "side",
    "agri": "pain", "stres": "stress", "hormon": "hormone", "doz": "dose", "baz": "base",
    "gen": "gene", "pil": "battery", "asi": "vaccine", "dil": "language", "veri": "data",
    "tani": "diagnosis", "model": "model",
}  # fmt: skip

#: Inflectional endings tried before an `_EXACT` lookup: plural, possessive,
#: genitive, accusative.
_ENDINGS = (
    "larinin", "lerinin", "lari", "leri", "lar", "ler", "sinin", "sini", "nin", "nun",
    "si", "su", "in", "un", "i", "u",
)  # fmt: skip

#: Untranslatable words that are the same in English and must not be dropped:
#: Greek letters, and words ending like a drug, enzyme or compound name
#: ("metformin", "lipase", "statin"). Capitalised words and acronyms in the
#: query as typed ("Alzheimer", "CRISPR") are kept too; see `_international`.
_GREEK = {"alpha", "alfa", "beta", "gamma", "delta", "kappa", "omega", "sigma", "tau"}
_INTERNATIONAL_ENDINGS = re.compile(
    r"(in|ine|ol|ide|ate|ase|mab|nib|pril|olol|statin|azole|mycin|cillin|vir)$"
)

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


def _bare_forms(folded: str) -> list[str]:
    """`folded` and its forms with one inflectional ending removed."""
    forms = [folded]
    for ending in _ENDINGS:
        if folded.endswith(ending) and len(folded) - len(ending) >= 2:
            forms.append(folded[: -len(ending)])
    return forms


def _lexicon(folded: str) -> str | None:
    for form in _bare_forms(folded):
        if form in _EXACT:
            return _EXACT[form]
    for stem, en in _STEMS_LONGEST_FIRST:
        if folded.startswith(stem):
            return en
    return None


def _international(original: str, folded: str) -> bool:
    """A word no rule translated that is very likely spelled the same in
    English: an acronym or a capitalised name in the query as typed
    ("CRISPR", "Alzheimer"), a Greek letter, or an ASCII word with a drug or
    compound ending ("metformin"). Kept in the query instead of dropped."""
    if not original.isascii():
        return False
    if original[:1].isupper():
        return True
    if folded in _GREEK:
        return True
    return len(folded) >= 7 and bool(_INTERNATIONAL_ENDINGS.search(folded))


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
    shown in the editable box, holding exactly the words `boolean` searched;
    `untranslated` lists the words left out of both.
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
    # Turkish letters, or a word only the Turkish lexicon knows, prove the
    # query is Turkish. Without that proof the spelling rules alone are weak
    # evidence -- "combat stress training" trips "-at" once.
    text = query or ""
    turkish = text != text.translate(_FOLD)
    for original in _WORD.findall(text):
        raw = original.lower()
        folded = raw.translate(_FOLD)
        if folded in _STOPWORDS or len(folded) < 2:
            continue
        from_lexicon = _lexicon(folded)
        english = from_lexicon or _anglicize(folded)
        if from_lexicon and from_lexicon != folded:
            turkish = True
        if english == folded or (not english and _international(original, folded)):
            # Same word in both languages ("vitamin", "CRISPR"): searchable
            # as is, but no evidence the query is Turkish.
            groups.append(folded)
            guess.append(folded)
        elif english:
            translated += 1
            alternatives = list(dict.fromkeys([raw, folded, english]))
            quoted = [f'"{a}"' if " " in a else a for a in alternatives]
            groups.append("(" + " OR ".join(quoted) + ")")
            guess.append(english)
        else:
            # Left out of `boolean`, so left out of `guess` too: the guess is
            # the editable box, and resubmitting it must search what was
            # searched — not a Turkish word the page says it dropped.
            untranslated.append(raw)
    if not translated:
        return None
    # Without Turkish evidence, a query mostly unreadable to these rules is
    # English, and dropping its other words would be worse than searching it
    # as typed. With it, the readable part is searched -- a Turkish query sent
    # to PubMed as typed finds nothing -- and the page lists the rest.
    if not turkish and len(untranslated) > translated:
        return None
    return LoanwordQuery(
        boolean=" AND ".join(groups), guess=" ".join(guess), untranslated=untranslated
    )
