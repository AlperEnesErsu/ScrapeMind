"""On-demand topic search handlers — the page the topbar search opens on Enter.

The page renders at once with the user's own matching papers; the live
results load into it with a second (HTMX) request, because PubMed and
OpenAlex together take a few seconds and the local half should not wait for
them. See `service/live_search.py` for why nothing is persisted until the user
adds a result.
"""

from __future__ import annotations

from flask import abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.core.audit.middleware import log_action
from app.modules.scrape import routes
from app.modules.scrape.routes import scrape_bp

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
