"""On-demand topic search: ask the sources now, keep nothing until asked.

Every other search in the app reads the local `papers` table, which only holds
what the nightly scan collected for someone's interests. A topic nobody follows
— "magnezyum bisglisinat" — was therefore unfindable until it was added as an
interest *and* a worker had scanned it. This module is the missing path:
query PubMed and OpenAlex while the user waits, show the results, and persist
a paper only when the user adds it to their library.

Same shape as `search_patents_live` (Faz 5.2): payloads out, no rows written,
`-1` sentinel for a source that failed so the page can say so.

Why only PubMed and OpenAlex
----------------------------
They are the two keyless catalogues with relevance ranking and abstracts.
arXiv is a physics/CS preprint server and returns unrelated papers for a
biomedical query; Crossref has no OR operator and mostly no abstracts;
Semantic Scholar needs a key to be usable at interactive rates.
"""

from __future__ import annotations

import dataclasses
import re
import unicodedata
from dataclasses import dataclass, field

import structlog
from sqlalchemy import func

from app.core.models.user import User
from app.extensions import db
from app.modules.scrape.doi import normalize_doi
from app.modules.scrape.query_translit import loanword_query
from app.modules.scrape.service.papers import link_user_paper, upsert_paper
from app.modules.scrape.sources import enabled_sources
from app.modules.scrape.sources.payload import PaperPayload

logger = structlog.get_logger()

#: Queried in this order; results are interleaved in the same order.
LIVE_SOURCES: tuple[str, ...] = ("openalex", "pubmed")

#: Per source. Two sources × 15 keeps the page to one screen of reading and
#: PubMed's efetch to one request.
LIVE_MAX_PER_SOURCE = 15

#: Upper bound on the query string accepted from the browser.
MAX_QUERY_LEN = 200


@dataclass(frozen=True)
class QueryReading:
    """How a user's query was turned into what the sources receive.

    `sent` goes to the sources; `english` is the readable English wording the
    page puts in the editable box; `method` says where it came from, so the
    page can be honest about a guess. `untranslated` lists words the
    deterministic rules could not read and left out of `sent`.
    """

    original: str
    sent: str
    english: str
    method: str  # "as_typed" | "edited" | "lexicon" | "stored" | "llm" | "rules"
    untranslated: list[str] = field(default_factory=list)

    @property
    def translated(self) -> bool:
        return self.method not in ("as_typed", "edited")


def _lexicon(q: str) -> str | None:
    from app.modules.scrape import ai_service

    hit = ai_service._lexicon_translation(q)
    return hit[0] if hit else None


def _stored(q: str) -> str | None:
    """An interest someone already follows has its English form on the global
    `Keyword` row — reuse it rather than paying for a translation twice."""
    from app.modules.academic.models import Keyword

    row = (
        Keyword.query.filter(func.lower(Keyword.value) == q.lower(), Keyword.value_en.isnot(None))
        .with_entities(Keyword.value_en)
        .first()
    )
    return row[0] if row else None


def _llm(q: str, user: User | None) -> str | None:
    from app.modules.scrape import ai_service

    if not ai_service.is_ai_enabled(user):
        return None
    try:
        resolved = ai_service.translate_keywords([q], user=user)
    except Exception:  # noqa: BLE001 — translation is an aid, never a blocker
        logger.exception("live_search_translate_failed", user_id=getattr(user, "id", None))
        return None
    hit = resolved.get(q) or {}
    return (hit.get("en") or "").strip() or None


def read_query(q: str, *, user: User | None = None, english: str | None = None) -> QueryReading:
    """Turn the user's query into English search terms.

    Order: an English wording the user typed themselves wins; then the
    curated lexicon, an already-translated `Keyword`, the LLM when one is
    configured, and finally the deterministic loanword rules — which is what
    makes the page useful on a deployment with no LLM at all. A query none of
    them changes is searched as typed, which is also the right thing for an
    English query.
    """
    q = (q or "").strip()[:MAX_QUERY_LEN]
    edited = (english or "").strip()[:MAX_QUERY_LEN]
    if edited:
        return QueryReading(q, edited, edited, "edited")
    if not q:
        return QueryReading(q, q, q, "as_typed")

    for method, resolve in (
        ("lexicon", _lexicon),
        ("stored", _stored),
        ("llm", lambda term: _llm(term, user)),
    ):
        en = resolve(q)
        if en and en.lower() != q.lower():
            return QueryReading(q, en, en, method)
        if en:
            # Resolved to itself: the query is already English.
            return QueryReading(q, q, q, "as_typed")

    rules = loanword_query(q)
    if rules is not None:
        return QueryReading(q, rules.boolean, rules.guess, "rules", list(rules.untranslated))
    return QueryReading(q, q, q, "as_typed")


@dataclass
class LiveResult:
    """One paper as shown on the page: a merged payload plus every source
    that returned it. `key` names the primary record for "add to library"."""

    payload: PaperPayload
    sources: list[str]
    #: Each source's own record page — the merged payload keeps only the
    #: primary's `url`, and a PubMed link is worth showing next to OpenAlex's.
    urls: dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str]:
        return self.payload.source, self.payload.external_id


def live_sources() -> dict:
    """The deployment's enabled sources among `LIVE_SOURCES`, in that order."""
    available = enabled_sources()
    return {name: available[name] for name in LIVE_SOURCES if name in available}


def _title_key(title: str) -> str:
    return re.sub(r"\W+", " ", (title or "").lower()).strip()


def _fill_empty(base: PaperPayload, other: PaperPayload) -> PaperPayload:
    """`base` with its empty fields taken from `other` — the same "fill the
    gaps, never overwrite" rule `upsert_paper` applies to stored rows. Each
    source has what the other lacks: OpenAlex the open-access location and
    citation count, PubMed the abstract more often."""
    updates = {}
    for f in dataclasses.fields(PaperPayload):
        if f.name in ("source", "external_id", "kind"):
            continue
        if not getattr(base, f.name) and getattr(other, f.name):
            updates[f.name] = getattr(other, f.name)
    return dataclasses.replace(base, **updates) if updates else base


def merge_results(per_source_payloads: list[list[PaperPayload]]) -> list[LiveResult]:
    """Interleave the sources' ranked lists and fold duplicates together.

    Interleaving keeps each source's own relevance order (rank 1 of every
    source before rank 2 of any). Duplicates are matched on normalised DOI,
    then on a punctuation-insensitive title — PubMed records without a DOI
    are common enough that DOI alone leaves visible doubles.
    """
    out: list[LiveResult] = []
    by_doi: dict[str, LiveResult] = {}
    by_title: dict[str, LiveResult] = {}
    longest = max((len(lst) for lst in per_source_payloads), default=0)
    for rank in range(longest):
        for payloads in per_source_payloads:
            if rank >= len(payloads):
                continue
            p = payloads[rank]
            doi = normalize_doi(p.doi) if p.doi else None
            tkey = _title_key(p.title)
            hit = (by_doi.get(doi) if doi else None) or by_title.get(tkey)
            if hit is not None:
                hit.payload = _fill_empty(hit.payload, p)
                if p.source not in hit.sources:
                    hit.sources.append(p.source)
            else:
                hit = LiveResult(payload=p, sources=[p.source])
                out.append(hit)
            if p.url and p.source not in hit.urls:
                hit.urls[p.source] = p.url
            if doi:
                by_doi.setdefault(doi, hit)
            if tkey:
                by_title.setdefault(tkey, hit)
    return out


def search_topic_live(
    query: str, *, max_per_source: int = LIVE_MAX_PER_SOURCE
) -> tuple[list[LiveResult], dict[str, int]]:
    """Query the live sources and return merged results, **persisting
    nothing**. `per_source` carries hit counts, `-1` for a source that failed
    — one failing source must not cost the user the other's results."""
    query = (query or "").strip()
    if not query:
        return [], {}
    collected: list[list[PaperPayload]] = []
    per_source: dict[str, int] = {}
    for name, source in live_sources().items():
        try:
            if name == "pubmed":
                payloads = source.search(query, max_results=max_per_source, sort="relevance")
            else:
                payloads = source.search(query, max_results=max_per_source)
        except Exception:  # noqa: BLE001 — report it, keep the others
            logger.exception("live_topic_search_failed", source=name)
            per_source[name] = -1
            continue
        per_source[name] = len(payloads)
        collected.append(list(payloads))
    return merge_results(collected), per_source


def library_links(user: User, results: list[LiveResult]) -> dict[tuple[str, str], int]:
    """`{result.key: user_paper_id}` for results already in `user`'s library
    (not hidden), matched the way `upsert_paper` would match them: DOI first,
    then `(source, external_id)` for every source that returned the paper."""
    from app.modules.scrape.models import Paper, UserPaper

    if not results:
        return {}
    dois = {normalize_doi(r.payload.doi) for r in results if r.payload.doi} - {None}
    rows = (
        db.session.query(Paper.id, Paper.doi, Paper.source, Paper.external_id, UserPaper.id)
        .join(UserPaper, UserPaper.paper_id == Paper.id)
        .filter(UserPaper.user_id == user.id, UserPaper.dismissed_at.is_(None))
        .filter(
            db.or_(
                Paper.doi.in_(dois) if dois else db.false(),
                db.tuple_(Paper.source, Paper.external_id).in_([r.key for r in results]),
            )
        )
        .all()
    )
    by_doi = {doi: up_id for _pid, doi, _s, _e, up_id in rows if doi}
    by_key = {(s, e): up_id for _pid, _doi, s, e, up_id in rows}
    out: dict[tuple[str, str], int] = {}
    for r in results:
        doi = normalize_doi(r.payload.doi) if r.payload.doi else None
        hit = by_doi.get(doi) if doi else None
        if hit is None:
            hit = by_key.get(r.key)
        if hit is not None:
            out[r.key] = hit
    return out


def fetch_live_record(source: str, external_id: str) -> PaperPayload | None:
    """Re-fetch one record from its source by id.

    "Add to library" sends only `(source, external_id)`; the server reads the
    record from the source itself, so nothing the browser sends ends up in
    `papers`. None for a source outside `LIVE_SOURCES` or an unknown id.
    """
    source_mod = live_sources().get(source)
    if source_mod is None:
        return None
    if source == "openalex":
        return source_mod.fetch_by_id(external_id)
    if source == "pubmed":
        return source_mod.fetch_by_pmid(external_id)
    return None


def add_live_result(user: User, source: str, external_id: str):
    """Persist one live result into `user`'s library. Returns
    `(UserPaper, created)`, or None when the record cannot be fetched.

    Idempotent, and like the patent module's `add_to_library`, it un-hides a
    paper the user once dismissed: asking to keep it is the newer instruction.
    """
    payload = fetch_live_record(source, external_id)
    if payload is None:
        return None
    paper = upsert_paper(payload)
    # None like `add_paper_from_url`: a stored label would freeze in one
    # language, and the query is not an interest the user follows.
    link, created = link_user_paper(user, paper, matched_keyword=None)
    if link.dismissed_at is not None:
        link.dismissed_at = None
        db.session.commit()
        created = True

    from app.modules.scrape.embedding_service import needs_embedding

    if needs_embedding(paper):
        try:
            from app.tasks.embedding_tasks import embed_paper_task

            embed_paper_task.delay(paper.id)
        except Exception:  # noqa: BLE001 — no broker: the nightly backfill catches it
            logger.warning("live_search_embed_enqueue_failed", paper_id=paper.id)
    logger.info("live_search_added", user_id=user.id, source=source, created=created)
    return link, created


# ----------------------------------------------------------------------------
# Authors — a researcher's name typed into the same search box
# ----------------------------------------------------------------------------

#: A query this many words long may be a person's name ("A. C. Cem Say" is
#: four, initials included). Shorter is a keyword, longer is a sentence.
_NAME_MIN_WORDS = 2
_NAME_MAX_WORDS = 5

#: Candidates asked of OpenAlex, and the most shown above the topic results.
_AUTHOR_CANDIDATES = 8
AUTHOR_SUGGESTIONS = 3

#: Works shown on an author's page. One OpenAlex page; the "most cited" view
#: is what reaches further back than the latest 25.
AUTHOR_WORKS_LIMIT = 25

_AUTHOR_ID_RE = re.compile(r"^A\d{1,12}$")


def _fold(text: str) -> str:
    """Lower-case, diacritics off — "Gülşen Eryiğit" and "gulsen eryigit" are
    the same name to a user typing without a Turkish keyboard. `ı` has no
    decomposition, so it is mapped by hand."""
    text = (text or "").replace("ı", "i").replace("İ", "I")
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def _name_words(text: str) -> list[str]:
    return re.findall(r"[a-z]+", _fold(text))


def could_be_a_name(query: str) -> bool:
    """Whether a query is shaped like a person's name — worth one OpenAlex
    author lookup. Cheap and permissive on purpose: `name_matches` is what
    decides whether a candidate is shown."""
    if any(ch.isdigit() for ch in query or ""):
        return False
    return _NAME_MIN_WORDS <= len(_name_words(query)) <= _NAME_MAX_WORDS


def name_matches(query: str, name: str) -> bool:
    """Every word of the query is in the candidate's name — whole, or as an
    initial ("A. C. Cem Say" ~ "Ahmet Celal Cem Say") — and at least one
    whole word is. OpenAlex's author search is fuzzy and ranks by prominence:
    "Yann LeCun" also returns his co-authors, and a topic query returns
    whoever writes about the topic. Showing only names the user actually
    typed keeps a topic search from sprouting a random researcher card.
    """
    query_words = _name_words(query)
    name_words = _name_words(name)
    if not query_words or not name_words:
        return False
    whole = False
    for word in query_words:
        if len(word) == 1:
            if not any(n.startswith(word) for n in name_words):
                return False
        elif word in name_words:
            whole = True
        elif not any(len(n) == 1 and word.startswith(n) for n in name_words):
            return False
    return whole


def authors_for_query(query: str, *, limit: int = AUTHOR_SUGGESTIONS) -> list[dict]:
    """Researchers whose name is the query — `search_authors` candidates
    (id, name, institution, counts, topics), never more than `limit`.

    An aid next to the topic results, never a blocker: no OpenAlex, a
    throttled budget or a failed request all return `[]`. Persists nothing;
    following is a separate, explicit step on the author's page.
    """
    from app.modules.scrape.sources import openalex_source

    query = (query or "").strip()
    if not could_be_a_name(query) or "openalex" not in live_sources():
        return []
    try:
        candidates = openalex_source.search_authors(query, limit=_AUTHOR_CANDIDATES)
    except Exception:  # noqa: BLE001 — the topic results still stand
        logger.warning("live_author_lookup_failed", exc_info=True)
        return []
    return [c for c in candidates if name_matches(query, c["name"])][:limit]


def valid_author_id(raw: str) -> str | None:
    """An OpenAlex author id (`A5023888391`) or None. The page's id comes
    from the URL, so it is checked before it reaches OpenAlex."""
    value = (raw or "").strip().upper()
    return value if _AUTHOR_ID_RE.match(value) else None


def author_works_live(
    author_id: str, *, sort: str = "recent"
) -> tuple[dict | None, list[LiveResult]]:
    """One author's profile and works, straight from OpenAlex, **persisting
    nothing** — the same contract as `search_topic_live`, so the page can
    reuse its cards and "add to library". `(None, [])` for an unknown id.
    Raises on a failed request; the route says so in place."""
    from app.modules.scrape.sources import openalex_source

    profile = openalex_source.fetch_author(author_id)
    if profile is None:
        return None, []
    payloads = openalex_source.works_by_author(
        profile["id"], max_results=AUTHOR_WORKS_LIMIT, sort=sort
    )
    return profile, merge_results([list(payloads)])
