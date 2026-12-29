"""Paper feed, detail, add-link, similar papers, chat and AI generation handlers."""

from __future__ import annotations

import re

import structlog
from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from flask_babel import gettext as _
from flask_login import current_user, login_required

from app.core.audit.middleware import log_action
from app.modules.scrape import routes
from app.modules.scrape.routes import scrape_bp
from app.modules.scrape.service import (
    FEED_SORTS,
    count_user_papers,
    get_user_paper,
    mark_seen,
)

logger = structlog.get_logger()


def _is_htmx() -> bool:
    return request.headers.get("HX-Request") == "true"


def _widget_ctx() -> dict:
    """Everything `_scraper_widget.html` needs when rendered standalone.

    The widget used to read `active_sources` from a global context processor
    that returned the *deployment's* enabled sources — so a user who had muted
    arXiv still saw an "arXiv" badge. `scan_status_context` supplies that
    user's effective set, plus the last/next scan times.
    """
    from app.modules.academic.service import list_user_keywords
    from app.modules.scrape.service import scan_status_context

    return {
        "has_interests": bool(list_user_keywords(current_user)),
        **scan_status_context(current_user),
    }


def _render_card(link, *, flash_msg=None, flash_kind=None):
    """Render a single paper card — swap target for HTMX action handlers."""
    return render_template(
        "scrape/_paper_card.html",
        r=link,
        flash_msg=flash_msg,
        flash_kind=flash_kind,
    )


# ----------------------------------------------------------------------------
# Views
# ----------------------------------------------------------------------------


#: Kinds the Discover filter knows how to name (`feed.html` holds the labels).
_FEED_KINDS = ("paper", "news", "video", "github", "link", "patent", "social")
_FEED_TABS = ("discover", "favorites", "dismissed")
_FEED_PER_PAGE = 25
#: Keeps OFFSET inside what Postgres accepts for a hand-typed page number.
_FEED_MAX_PAGE = 100_000


def _feed_filters() -> dict:
    """The feed's filters from the query string. Choices with a fixed set of
    values fall back to "not set"; source and interest are the reader's own
    data, so they are kept and the page shows them even when nothing matches."""

    def choice(name: str, allowed) -> str:
        value = request.args.get(name, "").strip()
        return value if value in allowed else ""

    return {
        "q": request.args.get("q", "").strip(),
        "semantic": request.args.get("semantic") == "1",
        "source": request.args.get("source", "").strip(),
        "keyword": request.args.get("keyword", "").strip(),
        "kind": choice("kind", _FEED_KINDS),
        "quartile": choice("quartile", ("Q1", "Q2", "Q3", "Q4")),
        "unseen": request.args.get("unseen") == "1",
        "sort": choice("sort", FEED_SORTS),
    }


@scrape_bp.route("/")
@login_required
def feed():
    from app.modules.academic.service import list_user_keywords
    from app.modules.scrape.service import (
        feed_filter_options,
        feed_papers_query,
        scan_status_context,
        sources_card_context,
    )

    view = request.args.get("view", "discover")
    if view not in {"discover", "favorites", "dismissed", "all"}:
        view = "discover"
    filters = _feed_filters()

    query = feed_papers_query(current_user, view=view, **filters)
    page = min(max(request.args.get("page", 1, type=int), 1), _FEED_MAX_PAGE)
    results = query.paginate(page=page, per_page=_FEED_PER_PAGE, error_out=False)
    if results.pages and page > results.pages:
        # Hiding the last page's cards shortens the list under the reader.
        results = query.paginate(page=results.pages, per_page=_FEED_PER_PAGE, error_out=False)

    options = feed_filter_options(current_user, view)
    # A filter that matches nothing here still has to show in its select.
    for name, key in (("source", "sources"), ("keyword", "keywords"), ("kind", "kinds")):
        if filters[name] and filters[name] not in options[key]:
            options[key].append(filters[name])

    return render_template(
        "scrape/feed.html",
        results=results,
        view=view,
        counts={v: count_user_papers(current_user, view=v) for v in _FEED_TABS},
        filters=filters,
        options=options,
        # Set filters only, for links that must carry them (tabs, clear).
        filter_args={k: "1" if v is True else v for k, v in filters.items() if v},
        # An order or a ranking mode narrows nothing; these do.
        is_filtered=any(v for k, v in filters.items() if k not in ("sort", "semantic")),
        folded_filter_count=sum(
            bool(filters[k]) for k in ("source", "keyword", "kind", "quartile", "unseen")
        ),
        has_interests=bool(list_user_keywords(current_user)),
        # `_sources_card.html`, folded behind "Manage sources": the next-scan
        # time and the custom-feed counts.
        **scan_status_context(current_user),
        **sources_card_context(current_user),
    )


@scrape_bp.route("/add-link", methods=["POST"])
@login_required
def add_link_route():
    """Manually add a web link to the user's library."""
    url = request.form.get("url", "").strip()
    if not url:
        if request.headers.get("HX-Request"):
            return (
                f'<div class="alert alert-warning py-2 mb-0 small">{_("Please enter a valid URL.")}</div>',
                400,
            )
        flash(_("Please enter a valid URL."), "warning")
        return redirect(url_for("scrape.feed"))

    try:
        from app.modules.scrape.service import add_paper_from_url

        link, created = add_paper_from_url(current_user, url)
        # Actor passed explicitly so core's audit middleware needs no
        # module-specific fallback (app/core never bends for app/modules).
        log_action(
            "add_paper_from_url",
            entity_type="paper",
            entity_id=link.paper_id,
            user_id=current_user.id,
        )
        msg = (
            _("Link added successfully.") if created else _("Link already exists in your library.")
        )
        if request.headers.get("HX-Request"):
            return render_template(
                "scrape/_paper_card.html",
                r=link,
                flash_msg=msg,
                flash_kind="success" if created else "info",
            )

        flash(msg, "success" if created else "info")
        return redirect(url_for("scrape.feed"))
    except ValueError as e:
        err_msg = str(e)
        if request.headers.get("HX-Request"):
            return f'<div class="alert alert-danger py-2 mb-0 small">{err_msg}</div>', 400
        flash(err_msg, "danger")
        return redirect(url_for("scrape.feed"))
    except Exception as e:
        logger.error("add_link_failed", user_id=current_user.id, url=url, error=str(e))
        err_msg = _("Failed to process URL. Please check the URL and try again.")
        if request.headers.get("HX-Request"):
            return f'<div class="alert alert-danger py-2 mb-0 small">{err_msg}</div>', 500
        flash(err_msg, "danger")
        return redirect(url_for("scrape.feed"))


def _get_internal_similar(link, limit=4):
    """Papers already in the user's own library that resemble this one.

    Uses pgvector cosine distance if the current paper has an embedding,
    attaching a `similarity_score` (0.0 .. 1.0) to each result.
    Falls back to matched keyword and category heuristics when embeddings
    are absent or return fewer than `limit` results.
    """
    from sqlalchemy import desc

    from app.extensions import db
    from app.modules.scrape.models import Paper, UserPaper

    similar = []
    seen_ids = set()

    # 1. Vector similarity (pgvector)
    if link.paper and link.paper.embedding is not None and link.paper.embedding_model:
        dist_col = Paper.embedding.cosine_distance(link.paper.embedding).label("dist")
        vector_matches = (
            db.session.query(UserPaper, dist_col)
            .join(Paper, UserPaper.paper_id == Paper.id)
            .filter(
                UserPaper.user_id == link.user_id,
                UserPaper.id != link.id,
                UserPaper.dismissed_at.is_(None),
                Paper.embedding.is_not(None),
                # Two stored vectors: comparable only if one model made both.
                Paper.embedding_model == link.paper.embedding_model,
            )
            .order_by(dist_col.asc())
            .limit(limit)
            .all()
        )
        for up, dist in vector_matches:
            if dist is not None and dist < 0.85:
                up.similarity_score = max(0.0, min(1.0, round(1.0 - float(dist), 2)))
                similar.append(up)
                seen_ids.add(up.id)

    # 2. Heuristic fallback (keyword/category) if we still need more items
    if len(similar) < limit:
        q = UserPaper.query.filter(
            UserPaper.user_id == link.user_id,
            UserPaper.id != link.id,
            UserPaper.dismissed_at.is_(None),
        )
        if seen_ids:
            q = q.filter(UserPaper.id.notin_(seen_ids))
        if link.matched_keyword:
            kw_matches = (
                q.filter(UserPaper.matched_keyword == link.matched_keyword)
                .order_by(desc(UserPaper.created_at))
                .limit(limit - len(similar))
                .all()
            )
            for m in kw_matches:
                similar.append(m)
                seen_ids.add(m.id)

    if len(similar) < limit:
        cat_list = link.paper.categories or [] if link.paper else []
        if cat_list:
            fallback_q = UserPaper.query.filter(
                UserPaper.user_id == link.user_id,
                UserPaper.id != link.id,
                UserPaper.dismissed_at.is_(None),
            )
            if seen_ids:
                fallback_q = fallback_q.filter(UserPaper.id.notin_(seen_ids))
            others = fallback_q.order_by(desc(UserPaper.created_at)).limit(20).all()
            for o in others:
                if len(similar) >= limit:
                    break
                o_cats = o.paper.categories or []
                if any(c in o_cats for c in cat_list):
                    similar.append(o)
                    seen_ids.add(o.id)

    return similar[:limit]


#: Crossref sometimes registers a paper's supporting information under its
#: own DOI — the article's DOI plus `.s001`. S2 knows the article, not the
#: supplement, so the lookup asks for the article. Only here: in `doi.py`'s
#: normalisation the two are different works and must stay apart.
_SUPPLEMENT_DOI = re.compile(r"\.s\d{3}$", re.IGNORECASE)


def _get_external_similar(link, limit=5):
    """Recommendations from the wider literature via the Semantic Scholar
    Recommendations API, as `(papers, unavailable)`.

    Network I/O + often rate-limited, so this is only ever called from the
    lazy-loaded /similar endpoint, never inline in the detail page.
    `unavailable` is True when S2 could not answer — the panel says so
    instead of looking like nothing is similar. A paper with no DOI or S2 id
    gets `([], False)`: there is nothing to ask.
    """
    from app.modules.scrape.sources.semantic_scholar_source import fetch_similar_papers

    paper_id_or_doi = (link.paper.doi and _SUPPLEMENT_DOI.sub("", link.paper.doi)) or (
        link.paper.external_id if link.paper.source == "semantic_scholar" else None
    )
    if not paper_id_or_doi:
        return [], False
    try:
        return fetch_similar_papers(paper_id_or_doi, limit=limit), False
    except Exception:  # noqa: BLE001 — SimilarUnavailableError or anything else: say so
        return [], True


@scrape_bp.route("/<int:user_paper_id>")
@login_required
def detail(user_paper_id: int):
    """Paper detail with a 4-mode toggle (Original / TR / AI Analysis / RAG Chat).

    Mode comes from `?mode=original|tr|ai|chat`; default is "original". We pull
    the cached translation/analysis up front so the partial doesn't have
    to know about ai_service — anything missing just renders the "not yet"
    state plus a "Generate" button that hits the HTMX trigger endpoint.
    """
    from app.modules.scrape.ai_service import is_ai_enabled

    link = get_user_paper(current_user, user_paper_id)
    if link is None:
        abort(404)
    mark_seen(link)

    mode = request.args.get("mode", "original")
    if mode not in {"original", "tr", "ai", "chat", "graph"}:
        mode = "original"

    # RAG Chat messages
    chat_messages = []
    if mode == "chat":
        from app.modules.scrape.models import PaperChatMessage

        chat_messages = (
            PaperChatMessage.query.filter_by(user_paper_id=link.id)
            .order_by(PaperChatMessage.created_at.asc())
            .all()
        )

    ai_enabled = is_ai_enabled(current_user)
    panels = {"tr": ["translation"], "ai": ["analysis"]}.get(mode, [])
    if mode == "ai" and link.paper.kind == "video":
        panels.append("video_summary")

    template = "scrape/_detail_content.html" if routes._is_htmx() else "scrape/detail.html"
    return render_template(
        template,
        r=link,
        mode=mode,
        ai_enabled=ai_enabled,
        ai_panels=routes.open_paper_panels(link, panels, ai_enabled=ai_enabled),
        chat_messages=chat_messages,
        chat_pending=routes.open_chat_jobs(chat_messages),
    )


@scrape_bp.route("/<int:user_paper_id>/citation-graph", methods=["GET"])
@login_required
def citation_graph(user_paper_id: int):
    """Return JSON citation graph (references + citations) for this paper."""
    from app.modules.scrape.citation_service import get_citation_graph_for_user

    link = get_user_paper(current_user, user_paper_id)
    if link is None:
        abort(404)

    graph_data = get_citation_graph_for_user(link.paper, current_user, link.id)
    return jsonify(graph_data)


@scrape_bp.route("/<int:user_paper_id>/citation-graph/add", methods=["POST"])
@login_required
def add_citation_paper(user_paper_id: int):
    """Add a paper found in the citation graph into user's library.

    The browser sends only the node's id; the record comes from the graph the
    server fetched. `papers` is shared between users, so a title, DOI or link
    taken from the request would be served to everyone whose scan later
    matches the same DOI.
    """
    from app.modules.scrape.citation_service import graph_node_payload
    from app.modules.scrape.service import link_user_paper, upsert_paper

    link = get_user_paper(current_user, user_paper_id)
    if link is None:
        abort(404)

    body = request.get_json(silent=True)
    data = body if isinstance(body, dict) else request.form
    payload = graph_node_payload(link.paper, data.get("id"))
    if payload is None:
        # No message: the page falls back to its own translated one.
        return jsonify({"status": "error"}), 404

    paper = upsert_paper(payload)
    new_link, created = link_user_paper(current_user, paper, matched_keyword="citation_graph")

    from app.modules.scrape.embedding_service import needs_embedding

    if needs_embedding(paper):
        try:
            from app.tasks.embedding_tasks import embed_paper_task

            embed_paper_task.delay(paper.id)
        except Exception:
            pass

    return jsonify(
        {
            "status": "ok",
            "created": created,
            "user_paper_id": new_link.id,
            "paper_id": paper.id,
        }
    )


@scrape_bp.route("/<int:user_paper_id>/similar", methods=["GET"])
@login_required
def similar(user_paper_id: int):
    """HTMX-loaded Similar Papers panel — internal (user's own library) plus
    external Semantic Scholar recommendations. Lazy so the S2 network call
    never blocks the detail page render."""
    link = get_user_paper(current_user, user_paper_id)
    if link is None:
        abort(404)
    external, external_unavailable = routes._get_external_similar(link, limit=5)
    return render_template(
        "scrape/_similar_papers.html",
        r=link,
        internal=routes._get_internal_similar(link, limit=4),
        external=external,
        external_unavailable=external_unavailable,
    )


@scrape_bp.route("/<int:user_paper_id>/chat", methods=["POST"])
@login_required
def send_chat_message(user_paper_id: int):
    """Queue a question about the paper; the answer arrives through the poll."""
    from app.extensions import db
    from app.modules.scrape import ai_jobs
    from app.modules.scrape.ai_service import is_ai_enabled
    from app.modules.scrape.models import PaperChatMessage

    link = get_user_paper(current_user, user_paper_id)
    if link is None:
        abort(404)
    if not is_ai_enabled(current_user):
        abort(400, "AI not enabled")

    question = request.form.get("message", "").strip()
    if not question:
        return "", 204

    message = PaperChatMessage(user_paper_id=link.id, role="user", content=question)
    db.session.add(message)
    db.session.flush()
    job, _error = ai_jobs.start(current_user, "chat", message.id)
    if job is None:
        # Nothing was saved. An error status keeps the question in the box;
        # the page shows the reason as a toast.
        return "", 429

    # Rendered through Jinja so both texts are escaped: raw HTML here would be
    # a stored-XSS hole.
    return render_template(
        "scrape/_chat_message.html", role="user", content=question
    ) + routes.render_chat_job(job)


def _generate(kind: str, user_paper_id: int):
    from app.modules.scrape.ai_service import is_ai_enabled

    link = get_user_paper(current_user, user_paper_id)
    if link is None:
        abort(404)
    if not is_ai_enabled(current_user):
        return render_template("scrape/_ai_disabled.html", kind=kind)
    return routes.request_paper_panel(kind, link, force=request.args.get("force") == "1")


@scrape_bp.route("/<int:user_paper_id>/analysis", methods=["POST"])
@login_required
def generate_analysis_route(user_paper_id: int):
    """HTMX: the AI analysis panel. `?force=1` ignores the cached one."""
    return _generate("analysis", user_paper_id)


@scrape_bp.route("/<int:user_paper_id>/video-summary", methods=["POST"])
@login_required
def generate_video_summary_route(user_paper_id: int):
    """HTMX: the video summary panel. `?force=1` ignores the cached one."""
    return _generate("video_summary", user_paper_id)


@scrape_bp.route("/<int:user_paper_id>/translate", methods=["POST"])
@login_required
def generate_translation_route(user_paper_id: int):
    """HTMX: the Turkish title and abstract. `?force=1` ignores the cached one."""
    return _generate("translation", user_paper_id)
