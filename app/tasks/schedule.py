"""Celery Beat periodic-task schedule.

Empty-friendly: Phase 2 slice 2 ships with one heartbeat to prove Beat
is wired up. Slice 3 (scraping) will populate this with per-source runs.

**All times below are local to `conf.timezone`, which `init_celery` sets from
`BABEL_DEFAULT_TIMEZONE` (Europe/Istanbul), NOT UTC.** `enable_utc=True` only
controls the wire format of message timestamps; crontab matching happens in
`conf.timezone`. Earlier comments here claimed these were UTC hours — they
never were, and `app/tasks/schedule_info.py` resolves next-run times in the
same timezone so what the UI shows matches what Beat does.

`scrape.run_for_all_users` and `feeds.link_for_all_users` do NOT enqueue every
user at the instant they fire: they spread users deterministically across
`SCAN_FANOUT_WINDOW_SECONDS` (see `app/tasks/fanout.py`), so the times below
are the *start* of each window.
"""

from celery.schedules import crontab

BEAT_SCHEDULE = {
    "core-heartbeat-every-minute": {
        "task": "core.heartbeat",
        "schedule": crontab(minute="*"),  # every minute
    },
    # RSS/industry feeds — global, single fetch for the whole deployment
    # (content is identical for every user). Runs before the nightly scrape
    # so freshly-ingested news is available for that same night's relevance
    # linking + digest.
    "feeds-ingest-nightly": {
        "task": "feeds.ingest_all",
        "schedule": crontab(hour=2, minute=45),
    },
    # Per-user YouTube channel ingestion (new videos + bounded transcript
    # summarization) — after the global feed ingest so it doesn't contend
    # with it, before the nightly scrape so it gets its own clear window.
    "channels-ingest-nightly": {
        "task": "channels.ingest_for_all_users",
        "schedule": crontab(hour=2, minute=55),
    },
    # Per-user patent scanning — its own window between channel ingestion and
    # the academic scrape. Separate from `scrape.run_for_all_users` on
    # purpose: patent sources are metered weekly, and an exhausted quota must
    # not be able to mark a user's academic scan "partial". A deployment
    # without EPO/PatentsView keys short-circuits here for the cost of one
    # registry lookup (see patent_tasks.ingest_for_all_users).
    "patents-ingest-nightly": {
        "task": "patents.ingest_for_all_users",
        "schedule": crontab(hour=3, minute=5),
    },
    # Weekly USPTO bulk load (Faz 8). USPTO publishes grants on Tuesdays, so
    # Wednesday gives the file a day to land. 04:45 sits after the three
    # retention purges (04:00/04:15/04:30) rather than among them: this one
    # holds a lock for minutes and would otherwise delay them.
    #
    # `day_of_week=3` is Wednesday (Celery counts Sunday as 0).
    "patents-bulk-weekly": {
        "task": "patents_bulk.refresh_window",
        "schedule": crontab(hour=4, minute=45, day_of_week=3),
    },
    # The purge runs on its own daily, not only after a load: a deployment
    # whose download is broken or switched off must still shed rows that have
    # fallen out of the window. A stale corpus is acceptable, an unbounded
    # one is not.
    "patents-bulk-purge-daily": {
        "task": "patents_bulk.purge_window",
        "schedule": crontab(hour=4, minute=50),
    },
    # Catch-up for claim-1 vectors. `refresh_window` already queues this after
    # each load; the daily run covers a provider that was down at the time.
    # After the purge, so nothing about to be deleted is paid for.
    "patents-bulk-embed-daily": {
        "task": "patents_bulk.embed_pending",
        "schedule": crontab(hour=4, minute=55),
    },
    # Nightly fan-out: at 03:15 every day, queue a scrape task for every
    # active user. Each per-user task picks up their keywords + identifiers
    # at that moment.
    "scrape-arxiv-nightly": {
        "task": "scrape.run_for_all_users",
        "schedule": crontab(hour=3, minute=15),
    },
    # Per-user author following — after the academic scrape (03:15) so the two
    # don't contend for the same OpenAlex budget at the same moment. Needs no
    # keys and no admin opt-in, so unlike patents it always fans out; a user
    # who follows nobody costs one indexed query.
    "authors-ingest-nightly": {
        "task": "authors.ingest_for_all_users",
        "schedule": crontab(hour=3, minute=25),
    },
    # Weekly citation alert — Monday, after author following (03:25) so the
    # two don't contend for the OpenAlex budget, before feed linking (03:45).
    # Monday so the news lands at the start of a working week, as with
    # `alerts-weekly`.
    "citations-weekly": {
        "task": "citations.check_for_all_users",
        "schedule": crontab(hour=3, minute=35, day_of_week=1),
    },
    # Per-user feed relevance scoring + linking — after the nightly scrape so
    # both flows don't contend, before the digest so linked news is included
    # in it.
    "feeds-link-nightly": {
        "task": "feeds.link_for_all_users",
        "schedule": crontab(hour=3, minute=45),
    },
    # Open-access full text — fetches papers that have an OA location and no
    # attempt recorded. Deliberately ahead of the embedding backfill: a paper
    # whose text arrives tonight should be embedded from that text tonight,
    # not from its abstract and then re-embedded a day later.
    "fulltext-fetch-nightly": {
        "task": "fulltext.fetch_pending",
        "schedule": crontab(hour=3, minute=50),
    },
    # Vector embeddings backfill — embeds newly surfaced papers where embedding
    # is NULL so semantic search & RAG have full coverage.
    "embeddings-backfill-nightly": {
        "task": "embeddings.embed_pending_papers",
        "schedule": crontab(hour=3, minute=55),
    },
    # Saved-search alerts (Faz 7.1). Deliberately last of the nightly chain:
    # a paper that arrived in tonight's scan, gained an abstract from a DOI
    # match and had its OA full text fetched at 03:50 should be announced
    # tonight, not tomorrow -- and a saved search can match on any of those.
    "alerts-daily": {
        "task": "alerts.run_for_all_users",
        "schedule": crontab(hour=4, minute=10),
        "kwargs": {"cadence": "daily"},
    },
    "alerts-weekly": {
        "task": "alerts.run_for_all_users",
        # Monday, so a weekly alert lands at the start of a working week
        # rather than into a weekend.
        "schedule": crontab(hour=4, minute=20, day_of_week=1),
        "kwargs": {"cadence": "weekly"},
    },
    # Audit retention sweep — after the nightly scrape so the two never
    # contend. AUDIT_RETENTION_DAYS=0 turns the sweep into a no-op.
    "audit-purge-nightly": {
        "task": "core.purge_audit_logs",
        "schedule": crontab(hour=4, minute=0),
    },
    # Drop revoked-token rows whose JWT has expired anyway.
    "revoked-tokens-purge-nightly": {
        "task": "core.purge_revoked_tokens",
        "schedule": crontab(hour=4, minute=15),
    },
    # Scan-history retention sweep — same contract as the audit purge.
    "scan-runs-purge-nightly": {
        "task": "scrape.purge_scan_runs",
        "schedule": crontab(hour=4, minute=30),
    },
    # Notification retention sweep — same contract as the audit purge.
    "notifications-purge-nightly": {
        "task": "core.purge_notifications",
        "schedule": crontab(hour=4, minute=35),
    },
    # LLM daily/weekly briefing — after the nightly scrape + purge sweeps so
    # the digest summarises a settled feed. 07:00 local: "ready before the
    # morning coffee", which is what the old (mistakenly UTC-labelled) 04:00
    # entry was aiming at.
    "digest-daily": {
        "task": "digest.run_for_all_users",
        "schedule": crontab(hour=7, minute=0),
        "args": ("daily",),
    },
    # Monday 07:30 local.
    "digest-weekly": {
        "task": "digest.run_for_all_users",
        "schedule": crontab(day_of_week=1, hour=7, minute=30),
        "args": ("weekly",),
    },
}
