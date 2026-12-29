"""AI work requested from a page runs in the `ai` queue, never in the request."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.modules.scrape import ai_jobs, ai_service
from app.modules.scrape.models import (
    AiJob,
    Paper,
    PaperAnalysis,
    PaperChatMessage,
    PaperTranslation,
    UserPaper,
)

ANALYSIS = {"tldr": "Kisa ozet.", "method": ["m"], "findings": ["f"], "limitations": []}


@pytest.fixture
def ai(monkeypatch):
    """A configured provider that answers `state["answer"]` and counts calls."""
    state: dict = {"answer": ANALYSIS, "calls": 0}

    def call(**kwargs):
        state["calls"] += 1
        if isinstance(state["answer"], Exception):
            raise state["answer"]
        return state["answer"], "raw"

    monkeypatch.setattr(ai_service, "is_ai_enabled", lambda user=None: True)
    monkeypatch.setattr(ai_service, "_call_llm", call)
    return state


@pytest.fixture
def queued(monkeypatch):
    """A broker that accepts the job and a worker that has not picked it up."""
    from app.tasks.ai_tasks import run_job

    sent: list[int] = []
    monkeypatch.setattr(run_job, "apply_async", lambda args, **kw: sent.append(args[0]))
    return sent


@pytest.fixture
def paper_link(db, auth_client):
    _client, uid = auth_client
    AiJob.query.delete()  # rows other test modules left behind
    paper = Paper(source="arxiv", external_id="aijobs-1", title="Job paper", abstract="Text.")
    db.session.add(paper)
    db.session.flush()
    link = UserPaper(user_id=uid, paper_id=paper.id)
    db.session.add(link)
    db.session.commit()
    paper_id = paper.id
    yield link
    db.session.rollback()
    AiJob.query.delete()
    PaperAnalysis.query.filter_by(paper_id=paper_id).delete()
    PaperTranslation.query.filter_by(paper_id=paper_id).delete()
    ids = [r.id for r in UserPaper.query.filter_by(paper_id=paper_id)]
    PaperChatMessage.query.filter(PaperChatMessage.user_paper_id.in_(ids)).delete()
    UserPaper.query.filter_by(paper_id=paper_id).delete()
    Paper.query.filter_by(id=paper_id).delete()
    db.session.commit()


def _user(uid):
    from app.core.models.user import User
    from app.extensions import db

    return db.session.get(User, uid)


class TestPaperPanels:
    def test_the_request_only_queues(self, auth_client, paper_link, ai, queued):
        client, _ = auth_client
        r = client.post(f"/papers/{paper_link.id}/analysis")
        body = r.get_data(as_text=True)
        assert r.status_code == 200
        assert ai["calls"] == 0
        job = AiJob.query.one()
        assert (job.kind, job.target_id, job.status) == ("analysis", paper_link.paper_id, "pending")
        assert queued == [job.id]
        assert f"/papers/ai-jobs/{job.id}" in body
        assert 'id="ai-analysis-panel"' in body

    @pytest.mark.parametrize(
        ("path", "answer", "expected"),
        [
            ("analysis", ANALYSIS, "Kisa ozet."),
            ("translate", {"title_translated": "Baslik", "abstract_translated": "Oz"}, "Baslik"),
        ],
    )
    def test_the_finished_result_is_shown(
        self, auth_client, paper_link, ai, path, answer, expected
    ):
        """These two used to answer "AI is not configured" after a successful run."""
        client, _ = auth_client
        ai["answer"] = answer
        body = client.post(f"/papers/{paper_link.id}/{path}").get_data(as_text=True)
        assert expected in body
        assert "ai-disabled" not in body

    def test_a_second_press_joins_the_running_job(self, auth_client, paper_link, ai, queued):
        client, _ = auth_client
        client.post(f"/papers/{paper_link.id}/analysis")
        client.post(f"/papers/{paper_link.id}/analysis?force=1")
        assert AiJob.query.count() == 1
        assert len(queued) == 1

    def test_a_cached_result_costs_no_job(self, auth_client, paper_link, ai):
        client, _ = auth_client
        client.post(f"/papers/{paper_link.id}/analysis")
        client.post(f"/papers/{paper_link.id}/analysis")
        assert AiJob.query.count() == 1
        assert ai["calls"] == 1

    def test_reopening_the_page_shows_the_running_job(self, auth_client, paper_link, ai, queued):
        client, _ = auth_client
        client.post(f"/papers/{paper_link.id}/analysis")
        body = client.get(f"/papers/{paper_link.id}?mode=ai").get_data(as_text=True)
        assert f"/papers/ai-jobs/{queued[0]}" in body

    def test_a_failure_says_so_and_keeps_the_old_result(self, auth_client, paper_link, ai):
        client, _ = auth_client
        client.post(f"/papers/{paper_link.id}/analysis")
        ai["answer"] = None
        body = client.post(f"/papers/{paper_link.id}/analysis?force=1").get_data(as_text=True)
        assert 'data-testid="ai-job-error"' in body
        assert "Kisa ozet." in body

    def test_a_dead_broker_is_reported_at_once(self, auth_client, paper_link, ai, monkeypatch):
        from app.tasks.ai_tasks import run_job

        def down(*a, **k):
            raise ConnectionError("no broker")

        monkeypatch.setattr(run_job, "apply_async", down)
        client, _ = auth_client
        body = client.post(f"/papers/{paper_link.id}/analysis").get_data(as_text=True)
        assert 'data-testid="ai-job-error"' in body
        assert AiJob.query.one().error == "queue_unavailable"


class TestPolling:
    def test_unchanged_state_sends_nothing(self, auth_client, paper_link, ai, queued):
        """204 leaves the panel alone, so a screen reader is not told twice."""
        client, uid = auth_client
        client.post(f"/papers/{paper_link.id}/analysis")
        job = AiJob.query.one()
        state = ai_jobs.state_of(job)
        assert client.get(f"/papers/ai-jobs/{job.id}?s={state}").status_code == 204
        assert client.get(f"/papers/ai-jobs/{job.id}?s=other").status_code == 200

    def test_the_result_arrives_through_the_poll(self, auth_client, paper_link, ai, queued):
        client, _ = auth_client
        client.post(f"/papers/{paper_link.id}/analysis")
        ai_jobs.run(queued[0])
        body = client.get(f"/papers/ai-jobs/{queued[0]}?s=pending").get_data(as_text=True)
        assert "Kisa ozet." in body
        assert "/papers/ai-jobs/" not in body  # polling stops

    def test_another_users_job_is_404(self, auth_client, paper_link, ai, db):
        from app.core.models.user import User

        client, _ = auth_client
        other = User(
            username="otherjobs",
            email="otherjobs@example.test",
            full_name="Other",
            password_hash="x",
        )
        db.session.add(other)
        db.session.flush()
        job = AiJob(user_id=other.id, kind="analysis", target_id=paper_link.paper_id)
        db.session.add(job)
        db.session.commit()
        assert client.get(f"/papers/ai-jobs/{job.id}").status_code == 404
        db.session.delete(db.session.get(User, other.id))
        db.session.commit()

    def test_a_stopped_worker_is_named(self, auth_client, paper_link, ai, queued, monkeypatch):
        monkeypatch.setattr(ai_jobs, "worker_is_down", lambda: True)
        client, _ = auth_client
        body = client.post(f"/papers/{paper_link.id}/analysis").get_data(as_text=True)
        assert 'data-testid="ai-job-no-worker"' in body


class TestRunning:
    def test_a_redelivered_message_does_not_pay_twice(self, auth_client, paper_link, ai, queued):
        client, _ = auth_client
        client.post(f"/papers/{paper_link.id}/analysis")
        ai_jobs.run(queued[0])
        ai_jobs.run(queued[0])
        assert ai["calls"] == 1

    def test_a_crash_is_recorded(self, auth_client, paper_link, ai):
        client, _ = auth_client
        ai["answer"] = RuntimeError("boom")
        client.post(f"/papers/{paper_link.id}/analysis")
        job = AiJob.query.one()
        assert (job.status, job.error) == ("error", "failed")

    def test_a_job_nobody_ran_times_out_and_is_not_run_later(
        self, auth_client, paper_link, ai, queued, db
    ):
        client, _ = auth_client
        client.post(f"/papers/{paper_link.id}/analysis")
        job = AiJob.query.one()
        job.created_at = datetime.now(UTC) - ai_jobs.PENDING_LIMIT - timedelta(minutes=1)
        db.session.commit()
        body = client.get(f"/papers/ai-jobs/{job.id}?s=pending-0").get_data(as_text=True)
        assert 'data-testid="ai-job-error"' in body
        ai_jobs.run(job.id)
        assert ai["calls"] == 0

    def test_purge_drops_old_rows_only(self, db, auth_client, paper_link):
        _client, uid = auth_client
        old = AiJob(user_id=uid, kind="analysis", target_id=1, status="ok")
        old.created_at = datetime.now(UTC) - timedelta(days=2)
        db.session.add_all([old, AiJob(user_id=uid, kind="analysis", target_id=2, status="ok")])
        db.session.commit()
        assert ai_jobs.purge() == 1
        assert AiJob.query.one().target_id == 2


class TestHourlyLimit:
    def test_past_the_limit_nothing_is_queued(
        self, app, auth_client, paper_link, ai, queued, monkeypatch
    ):
        monkeypatch.setitem(app.config, "AI_JOBS_PER_HOUR", 1)
        client, _ = auth_client
        client.post(f"/papers/{paper_link.id}/analysis")
        body = client.post(f"/papers/{paper_link.id}/translate").get_data(as_text=True)
        assert 'data-testid="ai-job-error"' in body
        assert len(queued) == 1

    def test_zero_turns_it_off(self, app, auth_client, paper_link, ai, queued, monkeypatch):
        monkeypatch.setitem(app.config, "AI_JOBS_PER_HOUR", 0)
        client, _ = auth_client
        client.post(f"/papers/{paper_link.id}/analysis")
        client.post(f"/papers/{paper_link.id}/translate")
        assert len(queued) == 2

    def test_a_refused_question_is_not_saved(
        self, app, auth_client, paper_link, ai, queued, monkeypatch
    ):
        """429, not 200: the page then keeps the question in the box."""
        monkeypatch.setitem(app.config, "AI_JOBS_PER_HOUR", 1)
        client, _ = auth_client
        client.post(f"/papers/{paper_link.id}/analysis")
        r = client.post(f"/papers/{paper_link.id}/chat", data={"message": "Neden?"})
        assert r.status_code == 429
        assert PaperChatMessage.query.filter_by(user_paper_id=paper_link.id).count() == 0


class TestChat:
    def test_two_questions_are_both_answered(self, auth_client, paper_link, ai, queued):
        client, _ = auth_client
        ai["answer"] = "Cevap."
        client.post(f"/papers/{paper_link.id}/chat", data={"message": "Bir?"})
        client.post(f"/papers/{paper_link.id}/chat", data={"message": "Iki?"})
        assert len(queued) == 2
        body = client.get(f"/papers/{paper_link.id}?mode=chat").get_data(as_text=True)
        assert body.count("/papers/ai-jobs/") == 2
        for job_id in queued:
            ai_jobs.run(job_id)
        roles = [m.role for m in PaperChatMessage.query.filter_by(user_paper_id=paper_link.id)]
        assert sorted(roles) == ["assistant", "assistant", "user", "user"]

    def test_a_failed_answer_is_not_stored_as_an_answer(self, auth_client, paper_link, ai):
        """It would go back to the model as something the assistant had said."""
        client, _ = auth_client
        ai["answer"] = None
        body = client.post(f"/papers/{paper_link.id}/chat", data={"message": "Bir?"}).get_data(
            as_text=True
        )
        assert 'data-testid="ai-job-error"' in body
        assert PaperChatMessage.query.filter_by(user_paper_id=paper_link.id).one().role == "user"


class TestTopicsOnPageLoad:
    @pytest.fixture
    def interest(self, auth_client, monkeypatch):
        from types import SimpleNamespace

        monkeypatch.setattr(
            "app.modules.academic.service.list_user_keywords",
            lambda user: [SimpleNamespace(value="zzqx unplaceable")],
        )

    def test_opening_a_page_never_waits_for_the_model(
        self, app, auth_client, paper_link, ai, queued, interest
    ):
        _client, uid = auth_client
        ai["answer"] = {"topics": ["physics"]}
        with app.test_request_context():
            assert ai_service.classify_user_topics(_user(uid)) == ["general"]
            assert ai_service.classify_user_topics(_user(uid)) == ["general"]
        assert ai["calls"] == 0
        assert len(queued) == 1
        ai_jobs.run(queued[0])
        with app.test_request_context():
            assert ai_service.classify_user_topics(_user(uid)) == ["physics"]

    def test_it_does_not_use_up_the_users_allowance(
        self, app, auth_client, paper_link, ai, queued, interest, monkeypatch
    ):
        monkeypatch.setitem(app.config, "AI_JOBS_PER_HOUR", 1)
        client, uid = auth_client
        with app.test_request_context():
            ai_service.classify_user_topics(_user(uid))
        client.post(f"/papers/{paper_link.id}/analysis")
        assert len(queued) == 2


class TestOtherKinds:
    def test_novelty_keeps_the_idea_only_while_it_works(self, auth_client, paper_link, ai, db):
        from app.modules.scrape.sources.payload import PaperPayload

        _client, uid = auth_client
        patent = PaperPayload(
            source="epo_ops",
            external_id="EP1",
            title="Sensor",
            abstract="A sensor.",
            authors=[],
            url="https://example.com/EP1",
            pdf_url=None,
            categories=["assignee:Acme"],
            published_at=datetime(2020, 1, 1, tzinfo=UTC),
        )
        ai["answer"] = {"verdict": "Yeni."}
        job, error = ai_jobs.start(
            _user(uid), "novelty", 7, ai_jobs.novelty_params("My idea", [patent])
        )
        assert error is None
        assert (job.status, job.result, job.params) == ("ok", {"verdict": "Yeni."}, None)

    def test_a_link_summary_does_not_replace_a_newer_abstract(
        self, auth_client, paper_link, ai, queued, db
    ):
        _client, uid = auth_client
        ai["answer"] = "Summary."
        ai_jobs.start_link_summary(_user(uid), paper_link.paper)
        paper_link.paper.abstract = "The real abstract."
        db.session.commit()
        ai_jobs.run(queued[0])
        db.session.refresh(paper_link.paper)
        assert paper_link.paper.abstract == "The real abstract."


def test_every_worker_command_reads_every_routed_queue():
    """A queue no worker reads fails silently: the job just never starts."""
    import re
    from pathlib import Path

    from app.core.health import _QUEUES
    from app.tasks import TASK_ROUTES

    root = Path(__file__).resolve().parents[2]
    routed = {r["queue"] for r in TASK_ROUTES.values()} | {"celery"}
    assert routed == set(_QUEUES)
    for name in ("docker/docker-compose.yml", "docker/docker-compose.prod.yml", "worker.bat"):
        text = (root / name).read_text(encoding="utf-8")
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith(("#", "::", "echo"))]
        read = {q for m in re.findall(r"-Q ([\w,]+)", "\n".join(lines)) for q in m.split(",")}
        assert routed <= read, name
