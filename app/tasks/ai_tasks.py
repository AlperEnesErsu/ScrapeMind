"""AI work a user is waiting for on a page. Logic: `scrape/ai_jobs.py`."""

from __future__ import annotations

from app.tasks import celery_app


# The hard limit stays under `ai_jobs.RUNNING_LIMIT`. No retries: the LLM layer
# already retries transient errors, and the page offers "Try again".
@celery_app.task(name="ai.run_job", soft_time_limit=420, time_limit=480)
def run_job(job_id: int) -> dict:
    from app.modules.scrape import ai_jobs

    return ai_jobs.run(job_id)


@celery_app.task(name="ai.purge_jobs")
def purge_jobs() -> dict:
    from app.modules.scrape import ai_jobs

    return {"deleted": ai_jobs.purge()}
