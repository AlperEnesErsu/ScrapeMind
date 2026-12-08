"""On-demand topic search handlers — the page the topbar search opens on Enter.

The page renders at once with the user's own matching papers; the live
results load into it with a second (HTMX) request, because PubMed and
OpenAlex together take a few seconds and the local half should not wait for
them. See `service/live_search.py` for why nothing is persisted until the user
adds a result.
"""

from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, url_for
from flask_babel import gettext as _
from flask_login import current_user, login_required

from app.core.audit.middleware import log_action
from app.modules.scrape import routes
from app.modules.scrape.routes import scrape_bp
from app.modules.scrape.service.live_search import LiveResult

#: Local matches shown above the live results — a reminder of what the user
#: already has, not a second results list.
_LOCAL_LIMIT = 5


def _query_args() -> tuple[str, str]:
    from app.modules.scrape.service.live_search import MAX_QUERY_LEN

    q = (request.args.get("q") or "").strip()[:MAX_QUERY_LEN]
    en = (request.args.get("en") or "").strip()[:MAX_QUERY_LEN]
    return q, en


@scrape_bp.route("/search", methods=["GET"])
@login_required
def live_search():
    from app.modules.scrape.service import list_user_papers, live_sources

    q, en = _query_args()
    local = list_user_papers(current_user, limit=_LOCAL_LIMIT, q=q) if len(q) >= 2 else []
    return render_template(
        "scrape/live_search.html",
        q=q,
        en=en,
        local=local,
        sources=live_sources(),
    )


@scrape_bp.route("/search/results", methods=["GET"])
@login_required
def live_search_results():
    from app.modules.scrape.service import library_links, read_query, search_topic_live

    q, en = _query_args()
    if len(q) < 2 and not en:
        return render_template("scrape/_live_results.html", reading=None, results=[])
    reading = read_query(q, user=current_user, english=en or None)
    results, per_source = search_topic_live(reading.sent)
    return render_template(
        "scrape/_live_results.html",
        reading=reading,
        results=results,
        per_source=per_source,
        in_library=library_links(current_user, results),
    )


@scrape_bp.route("/search/add", methods=["POST"])
@login_required
def live_search_add():
    from app.modules.scrape.service import add_live_result

    source = (request.form.get("source") or "").strip()
    external_id = (request.form.get("external_id") or "").strip()
    if not source or not external_id:
        abort(400)
    try:
        added = add_live_result(current_user, source, external_id)
    except Exception:  # noqa: BLE001 — the source failed; say so in place
        routes.logger.exception("live_search_add_failed", source=source)
        added = None
    if added is None:
        if routes._is_htmx():
            return render_template("scrape/_live_add.html", link=None, failed=True), 200
        abort(404)
    link, _created = added
    log_action("papers.live_search_add", entity_type="user_paper", entity_id=link.id)
    if routes._is_htmx():
        return render_template("scrape/_live_add.html", link=link, failed=False)
    return redirect(url_for("scrape.detail", user_paper_id=link.id))


# ----------------------------------------------------------------------------
# Authors — the same search box, answered with a researcher
# ----------------------------------------------------------------------------


@scrape_bp.route("/search/authors", methods=["GET"])
@login_required
def live_search_authors():
    """Researchers whose name is the query, loaded next to the topic results
    so a name typed into the topbar reaches that person's papers. Empty when
    the query is not name-shaped or nobody's name matches it."""
    from app.modules.scrape.service import authors_for_query

    q, _en = _query_args()
    return render_template("scrape/_live_authors.html", authors=authors_for_query(q), q=q)


def _sort_arg() -> str:
    sort = request.args.get("sort") or "recent"
    return sort if sort in ("recent", "cited") else "recent"


@scrape_bp.route("/search/author/<author_id>", methods=["GET"])
@login_required
def live_author(author_id: str):
    """One researcher's papers, live from OpenAlex — readable and addable
    before (and without) following them. Persists nothing."""
    from app.modules.scrape.models import UserAuthor
    from app.modules.scrape.ratelimit import SourceThrottledError
    from app.modules.scrape.service import author_works_live, library_links, valid_author_id

    clean = valid_author_id(author_id)
    if clean is None:
        abort(404)
    sort = _sort_arg()
    error = None
    profile: dict | None = None
    results: list[LiveResult] = []
    try:
        profile, results = author_works_live(clean, sort=sort)
    except SourceThrottledError:
        error = "busy"
    except Exception:  # noqa: BLE001 — a lookup failure is user-facing, not a 500
        routes.logger.exception("live_author_failed", author_id=clean)
        error = "unreachable"
    if profile is None and error is None:
        abort(404)

    followed = (
        UserAuthor.query.filter_by(user_id=current_user.id, openalex_id=clean).first()
        if profile is not None
        else None
    )
    return render_template(
        "scrape/live_author.html",
        author_id=clean,
        profile=profile,
        results=results,
        sort=sort,
        error=error,
        followed=followed,
        in_library=library_links(current_user, results),
    )


@scrape_bp.route("/search/author/<author_id>/follow", methods=["POST"])
@login_required
def live_author_follow(author_id: str):
    """Follow from the author's page, importing their recent papers now."""
    from app.modules.scrape.service import backfill_new_follow, follow_author, valid_author_id

    clean = valid_author_id(author_id)
    if clean is None:
        abort(404)
    row, error = follow_author(current_user, clean)
    if row is None:
        flash(str(error), "danger")
    else:
        log_action("user.author_followed", entity_type="user_author", entity_id=str(row.id))
        flash(follow_message(row, backfill_new_follow(current_user, row)), "success")
    return redirect(url_for("scrape.live_author", author_id=clean, sort=_sort_arg()))


def follow_message(row, added: int | None) -> str:
    """The flash after a follow, saying what reached the feed. Shared with
    the settings tab's follow so both say the same thing."""
    if added is None:
        return _(
            "Now following %(name)s. OpenAlex could not be reached for their papers — they will arrive with tonight's check.",
            name=row.author_name,
        )
    if added:
        return _(
            "Now following %(name)s — %(n)s of their papers were added to your feed.",
            name=row.author_name,
            n=added,
        )
    return _("Now following %(name)s.", name=row.author_name)
