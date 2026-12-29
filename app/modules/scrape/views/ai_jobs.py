"""The page side of `ai_jobs`: panels, and the endpoint they poll."""

from __future__ import annotations

from collections.abc import Callable

from flask import abort, render_template, request
from flask_login import current_user, login_required

from app.extensions import db
from app.modules.scrape import ai_jobs
from app.modules.scrape.models import AiJob, PaperChatMessage, UserPaper
from app.modules.scrape.routes import scrape_bp

#: kind -> (template, id of the element a poll replaces)
PAPER_PANELS = {
    "analysis": ("scrape/_ai_analysis.html", "ai-analysis-panel"),
    "translation": ("scrape/_ai_translation.html", "ai-translation-panel"),
    "video_summary": ("scrape/_video_summary.html", "video-summary-panel"),
}

#: kind -> renders a finished job
_RENDERERS: dict[str, Callable[[AiJob], str]] = {}


def register_renderer(kind: str, render: Callable[[AiJob], str]) -> None:
    _RENDERERS[kind] = render


def pending_ctx(job: AiJob) -> dict:
    state = ai_jobs.state_of(job)
    return {"job": job, "state": state, "no_worker": state == f"{ai_jobs.PENDING}-1"}


def render_pending(job: AiJob, panel_id: str, css: str = "ai-empty") -> str:
    return render_template(
        "scrape/_ai_job_pending.html", panel_id=panel_id, css=css, **pending_ctx(job)
    )


def _cached(kind: str, paper):
    from app.modules.scrape import ai_service

    getters = {
        "analysis": ai_service.get_analysis,
        "translation": ai_service.get_translation,
        "video_summary": ai_service.get_video_summary,
    }
    return getters[kind](paper)


def paper_panel(
    kind: str,
    link,
    *,
    job: AiJob | None = None,
    error: str | None = None,
    ai_enabled: bool = True,
) -> str:
    """One AI panel of the paper page: working, finished, or not made yet."""
    template, panel_id = PAPER_PANELS[kind]
    if job is not None and job.is_active:
        return render_pending(job, panel_id)
    if job is not None:
        error = job.error
    return render_template(
        template,
        r=link,
        ai_enabled=ai_enabled,
        no_transcript=error == "no_transcript",
        job_error=None if error == "no_transcript" else error,
        **{{"video_summary": "summary"}.get(kind, kind): _cached(kind, link.paper)},
    )


def open_paper_panels(link, kinds: list[str], *, ai_enabled: bool) -> dict[str, str]:
    """The panels of an opened paper page, picking up work already under way."""
    jobs = ai_jobs.active_jobs(current_user, kinds, [link.paper_id]) if kinds else {}
    return {
        kind: paper_panel(kind, link, job=jobs.get((kind, link.paper_id)), ai_enabled=ai_enabled)
        for kind in kinds
    }


def open_chat_jobs(messages: list[PaperChatMessage]) -> list[str]:
    questions = [m.id for m in messages if m.role == "user"]
    jobs = ai_jobs.active_jobs(current_user, ["chat"], questions)
    return [render_chat_job(job) for _key, job in sorted(jobs.items())]


def request_paper_panel(kind: str, link, *, force: bool) -> str:
    """Handle a "generate" press: cached result, or a job."""
    if not force and _cached(kind, link.paper) is not None:
        return paper_panel(kind, link)
    link_id = link.id
    job, error = ai_jobs.start(current_user, kind, link.paper_id, {"force": force})
    link = db.session.get(UserPaper, link_id)
    return paper_panel(kind, link, job=job, error=error)


def _render_paper_job(job: AiJob) -> str:
    link = UserPaper.query.filter_by(user_id=job.user_id, paper_id=job.target_id).first()
    return paper_panel(job.kind, link, job=job) if link is not None else ""


def render_chat_job(job: AiJob) -> str:
    if job.is_active:
        return render_pending(job, f"ai-job-{job.id}", "chat-message chat-message--assistant")
    reply = db.session.get(PaperChatMessage, (job.result or {}).get("message_id") or 0)
    if reply is not None:
        return render_template("scrape/_chat_message.html", role="assistant", content=reply.content)
    return render_template("scrape/_ai_job_notice.html", job_error=job.error or "failed")


def render_novelty_job(job: AiJob) -> str:
    if job.is_active:
        return render_pending(job, "novelty-panel")
    if job.error:
        return render_template("scrape/_ai_job_notice.html", job_error=job.error)
    return render_template("scrape/_novelty.html", assessment=job.result)


for _kind in PAPER_PANELS:
    register_renderer(_kind, _render_paper_job)
register_renderer("chat", render_chat_job)
register_renderer("novelty", render_novelty_job)


@scrape_bp.route("/ai-jobs/<int:job_id>", methods=["GET"])
@login_required
def ai_job_status(job_id: int):
    """Poll target of a waiting panel; replaces it once there is news.

    204 while nothing changed: HTMX then leaves the panel alone, so it does
    not flicker and a screen reader does not repeat it every two seconds.
    """
    ai_jobs.expire_stale(current_user.id)
    db.session.commit()
    job = AiJob.query.filter_by(id=job_id, user_id=current_user.id).first()
    if job is None or job.kind not in _RENDERERS:
        abort(404)
    if job.is_active and request.args.get("s") == ai_jobs.state_of(job):
        return "", 204
    return _RENDERERS[job.kind](job)
