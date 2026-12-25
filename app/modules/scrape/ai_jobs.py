"""AI work a user asks for from a page: queued, tracked, limited.

These calls used to run inside the web request. A slow model held a web
worker for minutes, gunicorn's 120 s timeout could kill the request after the
provider had already been paid, and a reload lost whatever was in progress.

One `ai_jobs` row per request is the source of truth. The page polls it, a
reload finds it again, and a second press joins it instead of paying twice.

A module that adds a kind of job registers how to run it here
(`register_runner`) and how to show it in `views/ai_jobs.py`
(`register_renderer`).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta

import structlog
from flask import current_app
from sqlalchemy import and_, or_

from app.extensions import db
from app.modules.scrape.models import AiJob, Paper, PaperChatMessage

logger = structlog.get_logger()

PENDING = "pending"
RUNNING = "running"

#: How long a job may wait for a worker, and then run, before the page is told
#: it failed. RUNNING_LIMIT stays above the task's hard time limit, so a job
#: that is still alive is never reported as dead.
PENDING_LIMIT = timedelta(minutes=15)
RUNNING_LIMIT = timedelta(minutes=10)

#: Rows are bookkeeping, not history; a novelty job also holds the user's
#: unpublished idea until it finishes.
KEEP_FOR = timedelta(days=1)

#: Work the application starts by itself. It must not use up what the user is
#: allowed to ask for.
_AUTOMATIC_KINDS = ("topics", "link_summary")


class JobFailedError(Exception):
    """A runner's expected failure. `code` picks the message the user sees."""

    def __init__(self, code: str = "failed"):
        super().__init__(code)
        self.code = code


Runner = Callable[[AiJob, object], dict | None]
_RUNNERS: dict[str, Runner] = {}


def register_runner(kind: str) -> Callable[[Runner], Runner]:
    def register(fn: Runner) -> Runner:
        _RUNNERS[kind] = fn
        return fn

    return register


def text_id(text: str) -> int:
    """A stable `target_id` for work that is about a text, not a row."""
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:15], 16)


# ----------------------------------------------------------------------------
# Starting and finding jobs
# ----------------------------------------------------------------------------


def _stale(now: datetime):
    return or_(
        and_(AiJob.status == PENDING, AiJob.created_at < now - PENDING_LIMIT),
        and_(AiJob.status == RUNNING, AiJob.started_at < now - RUNNING_LIMIT),
    )


def expire_stale(user_id: int) -> None:
    """Fail this user's jobs that no worker will finish. Does not commit."""
    now = datetime.now(UTC)
    AiJob.query.filter(AiJob.user_id == user_id, _stale(now)).update(
        {"status": "error", "error": "timeout", "params": None, "finished_at": now},
        synchronize_session=False,
    )


def start(user, kind: str, target_id: int, params: dict | None = None):
    """Queue a job, or join the one already under way.

    Returns `(job, None)`, or `(None, "rate_limited")` with the session rolled
    back, so whatever the caller added for this job goes with it. With an
    eager Celery (tests) the returned job is already finished.
    """
    from app.core.models.user import User

    user_id = user.id
    # Two presses at once would both find no active job. The lock makes the
    # second one wait for the first; NO KEY, so inserts that reference this
    # user are not blocked.
    db.session.query(User.id).filter_by(id=user_id).with_for_update(key_share=True).first()
    expire_stale(user_id)

    active = AiJob.query.filter(
        AiJob.user_id == user_id,
        AiJob.kind == kind,
        AiJob.target_id == target_id,
        AiJob.status.in_((PENDING, RUNNING)),
    ).first()
    if active is not None:
        db.session.commit()
        return active, None

    if kind not in _AUTOMATIC_KINDS and _limit_reached(user_id):
        db.session.rollback()
        logger.info("ai_job_rate_limited", user_id=user_id, kind=kind)
        return None, "rate_limited"

    job = AiJob(user_id=user_id, kind=kind, target_id=target_id, params=params)
    db.session.add(job)
    db.session.commit()
    _dispatch(job.id)
    db.session.refresh(job)
    return job, None


def _limit_reached(user_id: int) -> bool:
    limit = int(current_app.config.get("AI_JOBS_PER_HOUR", 30))
    if limit <= 0:
        return False
    used = AiJob.query.filter(
        AiJob.user_id == user_id,
        AiJob.kind.notin_(_AUTOMATIC_KINDS),
        AiJob.created_at > datetime.now(UTC) - timedelta(hours=1),
    ).count()
    return used >= limit


def _dispatch(job_id: int) -> None:
    from app.tasks.ai_tasks import run_job

    try:
        # No publish retries: a person is waiting for this response.
        run_job.apply_async((job_id,), retry=False)
    except Exception:  # noqa: BLE001 -- broker down: say so now, not in 15 minutes
        logger.exception("ai_job_dispatch_failed", job_id=job_id)
        db.session.rollback()
        _finish(job_id, PENDING, error="queue_unavailable")


def active_jobs(user, kinds: Iterable[str], target_ids: Iterable[int]) -> dict:
    """`{(kind, target_id): job}` for work still under way."""
    target_ids = list(target_ids)
    if not target_ids:
        return {}
    rows = AiJob.query.filter(
        AiJob.user_id == user.id,
        AiJob.kind.in_(list(kinds)),
        AiJob.target_id.in_(target_ids),
        AiJob.status.in_((PENDING, RUNNING)),
        ~_stale(datetime.now(UTC)),
    )
    return {(job.kind, job.target_id): job for job in rows}


def worker_is_down() -> bool:
    """True only when we know it. An unreadable Redis is "can't tell"."""
    from app.core.health import DOWN, system_health

    return system_health().get("worker") == DOWN


def state_of(job: AiJob) -> str:
    """What the page currently shows for `job`; the poll answers only a change."""
    if job.status == PENDING:
        return f"{PENDING}-{int(worker_is_down())}"
    return job.status


# ----------------------------------------------------------------------------
# Running
# ----------------------------------------------------------------------------


def run(job_id: int) -> dict:
    """Run one job. Never raises: the outcome is in the row.

    Only a `pending` row is claimed. Celery may deliver a message twice, and a
    job the page already gave up on must not be paid for afterwards.
    """
    from celery.exceptions import SoftTimeLimitExceeded

    from app.core.models.user import User

    claimed = AiJob.query.filter_by(id=job_id, status=PENDING).update(
        {"status": RUNNING, "started_at": datetime.now(UTC)}, synchronize_session=False
    )
    db.session.commit()
    job = db.session.get(AiJob, job_id, populate_existing=True) if claimed else None
    if job is None:
        return {"reason": "not_pending"}

    kind, user_id = job.kind, job.user_id
    result: dict | None = None
    error: str | None = None
    try:
        user = User.query.filter_by(id=user_id, deleted_at=None).first()
        runner = _RUNNERS.get(kind)
        if user is None or runner is None:
            raise JobFailedError("missing")
        result = runner(job, user)
    except JobFailedError as exc:
        error = exc.code
    except SoftTimeLimitExceeded:
        error = "timeout"
    except Exception:  # noqa: BLE001 -- any failure must reach the page
        logger.exception("ai_job_failed", job_id=job_id, kind=kind)
        error = "failed"
    db.session.rollback()
    _finish(job_id, RUNNING, error=error, result=result)
    return {"status": "error" if error else "ok", "error": error}


def _finish(job_id: int, from_status: str, *, error=None, result=None) -> None:
    AiJob.query.filter_by(id=job_id, status=from_status).update(
        {
            "status": "error" if error else "ok",
            "error": error,
            "result": result,
            # Done with it, and for a novelty check it is the user's idea.
            "params": None,
            "finished_at": datetime.now(UTC),
        },
        synchronize_session=False,
    )
    db.session.commit()


def purge() -> int:
    deleted = AiJob.query.filter(AiJob.created_at < datetime.now(UTC) - KEEP_FOR).delete(
        synchronize_session=False
    )
    db.session.commit()
    return int(deleted or 0)


# ----------------------------------------------------------------------------
# What each kind does
# ----------------------------------------------------------------------------


def _paper(job: AiJob) -> Paper:
    paper = Paper.query.filter_by(id=job.target_id, deleted_at=None).first()
    if paper is None:
        raise JobFailedError("missing")
    return paper


def _forced(job: AiJob) -> bool:
    return bool((job.params or {}).get("force"))


def _log(action: str, entity_type: str, entity_id, user, changes: dict) -> None:
    from app.core.audit.middleware import log_action

    log_action(
        action, entity_type=entity_type, entity_id=str(entity_id), changes=changes, user_id=user.id
    )


@register_runner("analysis")
def _run_analysis(job, user):
    from app.modules.scrape import ai_service

    paper, force = _paper(job), _forced(job)
    if ai_service.get_or_generate_analysis(paper, force=force, user=user) is None:
        raise JobFailedError()
    _log("paper.analysis_generated", "paper", paper.id, user, {"force": force})


@register_runner("translation")
def _run_translation(job, user):
    from app.modules.scrape import ai_service

    paper, force = _paper(job), _forced(job)
    if ai_service.get_or_generate_translation(paper, force=force, user=user) is None:
        raise JobFailedError()
    _log("paper.translation_generated", "paper", paper.id, user, {"force": force})


@register_runner("video_summary")
def _run_video_summary(job, user):
    from app.modules.scrape import ai_service
    from app.modules.scrape.sources.youtube_channel_source import fetch_transcript

    paper, force = _paper(job), _forced(job)
    if not force and ai_service.get_video_summary(paper) is not None:
        return
    transcript = fetch_transcript(paper.external_id)
    if not transcript:
        raise JobFailedError("no_transcript")
    if ai_service.generate_video_summary(paper, transcript, user=user) is None:
        raise JobFailedError()
    _log("paper.video_summary_generated", "paper", paper.id, user, {"force": force})


@register_runner("chat")
def _run_chat(job, user):
    """`target_id` is the question's message, so questions queue separately."""
    from app.modules.scrape import ai_service

    question = db.session.get(PaperChatMessage, job.target_id)
    if question is None or question.user_paper.user_id != user.id:
        raise JobFailedError("missing")
    link = question.user_paper
    earlier = (
        PaperChatMessage.query.filter(
            PaperChatMessage.user_paper_id == link.id, PaperChatMessage.id < question.id
        )
        .order_by(PaperChatMessage.id.asc())
        .all()
    )
    history = [{"role": m.role, "content": m.content} for m in earlier]
    answer = ai_service.ask_paper(link.paper, question.content, history=history, user=user)
    if not answer:
        raise JobFailedError()
    reply = PaperChatMessage(user_paper_id=link.id, role="assistant", content=answer)
    db.session.add(reply)
    db.session.commit()
    _log(
        "paper.chat_message_sent",
        "user_paper",
        link.id,
        user,
        {"question_length": len(question.content), "answer_length": len(answer)},
    )
    return {"message_id": reply.id}


@register_runner("topics")
def _run_topics(job, user):
    from app.modules.scrape import ai_service

    ai_service.resolve_user_topics(user)


def start_topics(user, keywords_hash: str) -> None:
    """Classify interests in the background, once per keyword set.

    Called while a page renders, so a finished or failed attempt must not be
    repeated on every load: a row for the same keywords is enough to skip.
    `purge` removes it after a day, which allows another attempt.
    """
    target_id = text_id(keywords_hash)
    if AiJob.query.filter_by(user_id=user.id, kind="topics", target_id=target_id).first():
        return
    start(user, "topics", target_id)


def start_link_summary(user, paper: Paper) -> None:
    """Replace a saved link's raw page text with a short summary."""
    start(user, "link_summary", paper.id, {"text": text_id(paper.abstract or "")})


@register_runner("link_summary")
def _run_link_summary(job, user):
    from app.modules.scrape import ai_service

    paper = _paper(job)
    summary = ai_service.summarize_web_content(paper.title, paper.abstract, user=user)
    if not summary:
        raise JobFailedError()
    # The row is shared. Something else may have filled in a real abstract
    # while the model was working; that one stays.
    db.session.refresh(paper)
    if text_id(paper.abstract or "") == (job.params or {}).get("text"):
        paper.abstract = summary
        db.session.commit()


def novelty_params(idea: str, patents: list) -> dict:
    """The parts of the live search results the assessment reads. The search
    itself is never stored, and `_finish` drops this again."""
    from app.modules.scrape import ai_service

    return {
        "idea": idea,
        "patents": [
            {
                "external_id": p.external_id,
                "title": p.title,
                "abstract": ai_service._truncate(p.abstract, ai_service.NOVELTY_ABSTRACT_CHARS),
                "categories": [c for c in (p.categories or []) if isinstance(c, str)],
                "published_at": p.published_at.isoformat() if p.published_at else None,
            }
            for p in patents[: ai_service.NOVELTY_MAX_ITEMS]
        ],
    }


@register_runner("novelty")
def _run_novelty(job, user):
    from types import SimpleNamespace

    from app.modules.scrape import ai_service

    params = job.params or {}
    patents = [
        SimpleNamespace(
            **{
                **p,
                "published_at": (
                    datetime.fromisoformat(p["published_at"]) if p["published_at"] else None
                ),
            }
        )
        for p in params.get("patents", [])
    ]
    assessment = ai_service.analyze_novelty(params.get("idea", ""), patents, user=user)
    if not assessment:
        raise JobFailedError()
    return assessment
