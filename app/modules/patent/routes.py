"""Patent tracking pages.

Two routes for now: the window itself, and one patent read the way a patent is
actually read — claim 1 first, then the tree under it. Search arrives in 8.4.

Both must render on an empty corpus. Until the weekly load lands in 8.3 the
corpus *is* empty, and a page that only works once data exists cannot be
reviewed before then.
"""

import structlog
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_babel import gettext as _
from flask_login import login_required

from app.core.audit.middleware import log_action
from app.core.auth.decorators import permission_required
from app.extensions import db
from app.modules.patent import service

logger = structlog.get_logger()

patent_bp = Blueprint("patent", __name__, template_folder="templates")


@patent_bp.route("/")
@login_required
def index():
    """The window: what is in it, how wide it is, and what arrived last."""
    return render_template(
        "patent/index.html",
        stats=service.window_stats(),
        documents=service.recent_documents(),
        window_start=service.window_start(),
    )


@patent_bp.route("/search")
@login_required
def search():
    """Full-text search over the window, claims as their own scope.

    Declared before `/<doc_number>` for readers; Werkzeug would prefer the
    static rule anyway, so no patent number can shadow it.
    """
    from app.modules.patent import search as patent_search

    filters = patent_search.SearchFilters.from_args(request.args)
    page = request.args.get("page", 1, type=int)
    results = None
    snippets = {}
    similarity: dict[int, float] = {}
    semantic_unavailable = False
    capped_total = None
    if not filters.is_empty:
        if filters.semantic and filters.q:
            from flask_login import current_user

            hybrid = patent_search.hybrid_search(filters, page, user=current_user)
            results = hybrid.pagination
            similarity = hybrid.similarity
            semantic_unavailable = not hybrid.semantic_used
            if hybrid.capped:
                capped_total = hybrid.text_total
        else:
            results = patent_search.build_query(filters).paginate(
                page=page, per_page=patent_search.PER_PAGE, error_out=False
            )
        snippets = patent_search.snippets_for(results.items, filters.q, scope=filters.scope)
        if similarity:
            snippets.update(
                patent_search.scope_claim_snippets(results.items, exclude=set(snippets))
            )
    return render_template(
        "patent/search.html",
        filters=filters,
        results=results,
        snippets=snippets,
        similarity=similarity,
        capped_total=capped_total,
        candidates=patent_search.CANDIDATES,
        # Asked for semantic, got full text only. Said out loud so lexical
        # results are never mistaken for meaning-based ones.
        semantic_unavailable=semantic_unavailable,
        # Text that reduces to stopwords only is ignored by the query; saying
        # so stops "no results" from reading as "nobody claims this".
        # Semantic search does not need searchable words, so the warning only
        # applies when full text is all that ran.
        query_ignored=bool(filters.q)
        and not (filters.semantic and similarity)
        and not patent_search.query_is_meaningful(filters.q),
    )


@patent_bp.route("/<doc_number>")
@login_required
def detail(doc_number: str):
    document = service.get_document(doc_number)
    if document is None:
        abort(404)
    from flask_login import current_user

    return render_template(
        "patent/detail.html",
        document=document,
        claim_tree=service.claim_tree(document),
        in_library=service.in_library(current_user, document),
        # Readings already paid for are shown on load; only a miss costs a call.
        explanations=_cached_explanations(document),
        ai_available=_ai_available(current_user),
        claim_panels=_open_claim_jobs(document, current_user),
    )


def _cached_explanations(document) -> dict:
    from app.modules.patent import explain
    from app.modules.patent.models import PatentClaimExplanation

    claim_ids = [c.id for c in document.claims]
    if not claim_ids:
        return {}
    rows = PatentClaimExplanation.query.filter(
        PatentClaimExplanation.patent_claim_id.in_(claim_ids),
        PatentClaimExplanation.target_lang == explain.TARGET_LANG,
    ).all()
    return {row.patent_claim_id: row for row in rows}


def _ai_available(user) -> bool:
    from app.modules.scrape.ai_service import is_ai_enabled

    return is_ai_enabled(user)


@patent_bp.route("/<doc_number>/claims/<int:number>/explain", methods=["POST"])
@login_required
def explain_claim(doc_number: str, number: int):
    """HTMX: a plain-language reading of one claim, swapped in beside it."""
    from flask_login import current_user

    from app.modules.patent import explain
    from app.modules.patent.models import PatentClaim
    from app.modules.scrape import ai_jobs

    document = service.get_document(doc_number)
    if document is None:
        abort(404)
    claim = PatentClaim.query.filter_by(patent_document_id=document.id, number=number).first()
    if claim is None:
        abort(404)
    if not _ai_available(current_user):
        return render_template("patent/_claim_explanation.html", claim=claim, ai_available=False)

    force = request.args.get("force") == "1"
    if not force and explain.cached(claim) is not None:
        return _claim_panel(claim)
    claim_id = claim.id
    job, error = ai_jobs.start(current_user, "claim", claim_id, {"force": force})
    return _claim_panel(db.session.get(PatentClaim, claim_id), job=job, error=error)


def _claim_panel(claim, *, job=None, error: str | None = None) -> str:
    from app.modules.patent import explain
    from app.modules.scrape import routes as scrape_routes

    if job is not None and job.is_active:
        return scrape_routes.render_pending(job, f"claim-explain-{claim.id}", "mt-1")
    if job is not None:
        error = job.error
    return render_template(
        "patent/_claim_explanation.html",
        claim=claim,
        document=claim.document,
        reading=explain.cached(claim),
        job_error=error,
        ai_available=True,
    )


def _open_claim_jobs(document, user) -> dict[int, str]:
    """Readings still being written, so reopening the page finds them."""
    from app.modules.scrape import ai_jobs

    claims = {c.id: c for c in document.claims}
    jobs = ai_jobs.active_jobs(user, ["claim"], claims)
    return {
        claim_id: _claim_panel(claims[claim_id], job=job) for (_, claim_id), job in jobs.items()
    }


def _render_claim_job(job) -> str:
    from app.modules.patent.models import PatentClaim

    claim = db.session.get(PatentClaim, job.target_id)
    return _claim_panel(claim, job=job) if claim is not None else ""


def _run_claim_job(job, user) -> None:
    from app.modules.patent import explain
    from app.modules.patent.models import PatentClaim
    from app.modules.scrape.ai_jobs import JobFailedError

    claim = db.session.get(PatentClaim, job.target_id)
    if claim is None:
        raise JobFailedError("missing")
    force = bool((job.params or {}).get("force"))
    if not force and explain.cached(claim) is not None:
        return
    if explain.generate(claim, user=user) is None:
        raise JobFailedError()
    log_action(
        "patent.claim_explained",
        entity_type="patent",
        entity_id=f"{claim.document.doc_number}#{claim.number}",
        changes={"force": force},
        user_id=user.id,
    )


def _register_ai_job() -> None:
    from app.modules.scrape import ai_jobs
    from app.modules.scrape import routes as scrape_routes

    ai_jobs.register_runner("claim")(_run_claim_job)
    scrape_routes.register_renderer("claim", _render_claim_job)


_register_ai_job()


@patent_bp.route("/<doc_number>/library", methods=["POST"])
@login_required
def add_to_library(doc_number: str):
    """Keep one patent past the rolling window."""
    from flask_login import current_user

    document = service.get_document(doc_number)
    if document is None:
        abort(404)
    _link, created = service.add_to_library(current_user, document)
    log_action(
        "patent.add_to_library",
        entity_type="patent",
        entity_id=document.doc_number,
        changes={"created": created},
    )
    if created:
        flash(
            _("Added to your library. It stays there after it leaves the tracking window."),
            "success",
        )
    else:
        flash(_("This patent is already in your library."), "info")
    return redirect(url_for("patent.detail", doc_number=document.doc_number))


# Whitelist, same shape as `tasks_admin._TRIGGERS`: the browser names an
# action, never a task. An arbitrary task name can not be dispatched from here.
_TRIGGERS = {
    "refresh": "patents_bulk.refresh_window",
    "purge": "patents_bulk.purge_window",
}


@patent_bp.route("/admin")
@login_required
@permission_required("patents.manage")
def admin():
    """Window health, what the next load will do, and the last runs.

    Reads the worker state from `system_health` rather than asking Celery
    directly: a queued load with no worker to take it looks exactly like a
    load that is running, and the panel must not let those read the same.
    """
    from app.core.health import system_health

    return render_template(
        "patent/admin.html",
        stats=service.window_stats(),
        settings=service.load_settings(),
        runs=service.recent_runs(),
        worker_ok=system_health().get("worker") == "ok",
    )


@patent_bp.route("/admin/run/<action>", methods=["POST"])
@login_required
@permission_required("patents.manage")
def admin_run(action: str):
    task_name = _TRIGGERS.get(action)
    if task_name is None:
        flash(_("Unknown task."), "danger")
        return redirect(url_for("patent.admin"))

    if action == "refresh":
        from app.modules.patent.uspto import credentials_ok

        if not credentials_ok():
            # The button is disabled in this state; this covers a stale page or
            # a hand-made POST. Queuing it would only produce a skipped run
            # reported here as "queued".
            flash(_("The weekly load needs a USPTO Open Data Portal API key."), "warning")
            return redirect(url_for("patent.admin"))

    from app.tasks import celery_app

    result = celery_app.send_task(task_name)
    task_id = getattr(result, "id", None)
    log_action(
        "patent.manual_trigger",
        entity_type="celery_task",
        entity_id=task_name,
        changes={"task_id": task_id},
    )
    logger.info("patent_manual_trigger", task=task_name, task_id=task_id)

    messages = {
        "refresh": _("Weekly patent load queued."),
        "purge": _("Patent window cleanup queued."),
    }
    flash(messages[action], "success")
    return redirect(url_for("patent.admin"))
