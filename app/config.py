import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# .env dosyasini en erken noktada yukle — class body'deki os.environ[] cagrilari oncesinde
load_dotenv(BASE_DIR / ".env", override=False)


class BaseConfig:
    # Lazy fallback so importing this module (e.g. during alembic env.py or
    # CI's lint phase) doesn't crash before TestingConfig has a chance to
    # override. The fallback is intentionally insecure-looking so any
    # production deployment without SECRET_KEY in env stands out in logs.
    SECRET_KEY = os.environ.get("SECRET_KEY", "")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    BABEL_DEFAULT_LOCALE = os.getenv("BABEL_DEFAULT_LOCALE", "tr")
    BABEL_DEFAULT_TIMEZONE = os.getenv("BABEL_DEFAULT_TIMEZONE", "Europe/Istanbul")
    BABEL_TRANSLATION_DIRECTORIES = str(BASE_DIR / "translations")
    SUPPORTED_LOCALES = ["tr", "en"]

    WTF_CSRF_ENABLED = True
    # Bound to the session, not to a clock. Flask-WTF's default is 3600s, which
    # is a default rather than a decision anyone made here, and it fails badly
    # in this app specifically: researchers leave a tab open across a working
    # day, and after an hour every HTMX form on that page stops working. The
    # server answers a bare 400 that HTMX does not surface, so the box simply
    # does nothing (docs/PRELAUNCH.md Y3).
    #
    # `None` does not mean "no protection": the token is still signed with
    # SECRET_KEY and tied to the session's own CSRF value, so using one still
    # requires the victim's session. The time limit guards against a *leaked*
    # token being replayed later -- and this app never puts the token in a URL,
    # only in form bodies and the X-CSRFToken header, with a Referrer-Policy
    # (PR #81) that keeps URLs from travelling off-site anyway.
    WTF_CSRF_TIME_LIMIT = None

    # How many reverse proxies sit in front of this app. 0 disables the
    # X-Forwarded-* handling entirely.
    #
    # This number is dangerous in one direction only, and it is worth being
    # explicit about which. Too LOW and the app sees the proxy's own IP -- rate
    # limits collapse into one shared bucket, which is the bug this setting was
    # added to fix. Too HIGH and the app trusts a hop that does not exist, so a
    # client can prepend any address it likes to X-Forwarded-For and *choose*
    # its own rate-limit bucket. The second is worse than the first.
    #
    # So it defaults to 0 -- off, trusting nothing -- and is turned on
    # deliberately. ProductionConfig sets 1 to match the single nginx in
    # docs/DEPLOYMENT.md §3. A deployment that adds a load balancer in front of
    # nginx has to raise this to 2, and nothing will remind it to; that is the
    # cost of the safe default.
    PROXY_FIX_HOPS = int(os.getenv("PROXY_FIX_HOPS", "0"))

    # Largest request body Flask will read. nginx already stops anything over
    # `client_max_body_size 3m` (docs/DEPLOYMENT.md §3), so in production this
    # is the second line, not the first -- but a deployment that skips nginx,
    # or retypes its config wrong, would otherwise buffer whatever it is sent.
    # 3 MiB matches nginx: the largest legitimate body is a 2 MB avatar plus
    # multipart overhead.
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_CONTENT_LENGTH", str(3 * 1024 * 1024)))

    # `script-src` ships report-only first (PRELAUNCH Y4 step 3): violations are
    # logged by /csp-report while nothing is blocked. Flip this once a release
    # has run clean, and the same directive moves into the enforced header.
    CSP_ENFORCE_SCRIPT_SRC = os.getenv("CSP_ENFORCE_SCRIPT_SRC", "false").lower() == "true"
    CSP_ENFORCE_STYLE_SRC = os.getenv("CSP_ENFORCE_STYLE_SRC", "false").lower() == "true"

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    # Named, not Flask's default "session". Cookies are scoped by host, NOT by
    # port, so on a developer machine running several local apps every one of
    # them writes a "session" cookie for `localhost` and they overwrite each
    # other. Flask can't decrypt a cookie signed with another app's SECRET_KEY,
    # so it silently discards it — and the first thing the user sees is
    #
    #     Bad Request — The CSRF session token is missing.
    #
    # which sends you looking at CSRF instead of at cookie collision.
    SESSION_COOKIE_NAME = "scrapemind_session"
    # Same reasoning for the "remember me" cookie, which Flask-Login names
    # "remember_token" by default.
    REMEMBER_COOKIE_NAME = "scrapemind_remember"
    # Flask-Login does not inherit the SESSION_COOKIE_* hardening above -- it
    # has its own keys and its own defaults, and its default for SECURE is
    # False. This cookie is a persistent authentication token that outlives the
    # session cookie, so leaving it the weaker of the two undoes the point of
    # hardening the session cookie at all. SECURE is set in ProductionConfig,
    # next to SESSION_COOKIE_SECURE, so the two cannot drift apart.
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"

    # "Remember me" makes the session cookie itself last this long (sliding:
    # renewed on every request) instead of issuing Flask-Login's remember
    # cookie. That cookie holds only a user id, so nothing could revoke it --
    # see `_register_session_guard`.
    PERMANENT_SESSION_LIFETIME = timedelta(days=31)

    # `RATELIMIT_STORAGE_URI`, not `..._URL`. Flask-Limiter renamed the key and
    # reads only the URI spelling -- so the old one sat in this file being set,
    # documented in .env.example, and read by nobody. A deployment could put a
    # Redis URL in it and still get per-process in-memory counters, silently.
    # Verified against 4.1.1: with `RATELIMIT_STORAGE_URL=redis://...` the
    # limiter still reported `MemoryStorage`.
    #
    # The old env var name is still honoured so an existing .env keeps working,
    # but the config key -- the thing the library actually looks at -- is now
    # spelled the way the library spells it.
    RATELIMIT_STORAGE_URI = os.getenv(
        "RATELIMIT_STORAGE_URI",
        os.getenv("RATELIMIT_STORAGE_URL", "memory://"),
    )

    # Email (Flask-Mail)
    # MAIL_SERVER bos kalirsa: dev modu — gercek SMTP cagrisi yapilmaz, link `flash` ile gosterilir.
    # MAIL_USE_TLS (587/STARTTLS) ve MAIL_USE_SSL (465) birbirini disar. Ayni anda ikisini true verme.
    MAIL_SERVER = os.getenv("MAIL_SERVER", "")
    MAIL_PORT = int(os.getenv("MAIL_PORT", "587"))
    MAIL_USE_TLS = os.getenv("MAIL_USE_TLS", "true").lower() == "true"
    MAIL_USE_SSL = os.getenv("MAIL_USE_SSL", "false").lower() == "true"
    MAIL_USERNAME = os.getenv("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.getenv("MAIL_PASSWORD", "")
    MAIL_DEFAULT_SENDER = os.getenv("MAIL_DEFAULT_SENDER", "noreply@example.com")
    # Explicit override beats inference: useful for staging where MAIL_SERVER is set
    # but you want to *temporarily* suppress real sends without unsetting credentials.
    _mail_suppress_env = os.getenv("MAIL_SUPPRESS_SEND")
    MAIL_SUPPRESS_SEND = (
        _mail_suppress_env.lower() == "true"
        if _mail_suppress_env is not None
        else not bool(MAIL_SERVER)
    )

    # Absolute base URL for links we put in outbound mail and notifications.
    # A task has an app context but no request, so `url_for(..., _external=True)`
    # has nothing to build a host from — every such link was hardcoded to
    # localhost before this existed. Trailing slashes are stripped by callers.
    APP_BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:5000")

    # Celery (Phase 2). Broker + result backend share the same Redis instance.
    _REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", _REDIS_URL)
    CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", _REDIS_URL)
    CELERY_TASK_ALWAYS_EAGER = False  # overridden in TestingConfig
    # Global task time limits. Without these a single hung network call pins a
    # worker slot forever; soft raises SoftTimeLimitExceeded (catchable, lets a
    # task commit what it has), hard SIGKILLs the child. Per-task decorators
    # override these where a tighter budget makes sense (e.g. feed fetching).
    CELERY_TASK_SOFT_TIME_LIMIT = int(os.getenv("CELERY_TASK_SOFT_TIME_LIMIT", "600"))
    CELERY_TASK_TIME_LIMIT = int(os.getenv("CELERY_TASK_TIME_LIMIT", "900"))

    GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
    GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")

    MICROSOFT_CLIENT_ID = os.getenv("MICROSOFT_CLIENT_ID", "")
    MICROSOFT_CLIENT_SECRET = os.getenv("MICROSOFT_CLIENT_SECRET", "")
    MICROSOFT_TENANT_ID = os.getenv("MICROSOFT_TENANT_ID", "common")

    # Anthropic Claude API — powers paper AI analysis + translation.
    # When empty, /papers/<id>?mode=ai shows a "configure to enable" panel
    # instead of crashing. Set in production to switch the feature on.
    ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
    ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")

    # LLM provider abstraction (Faz 1 digest) — "openrouter" | "ollama" | "anthropic".
    # Default is openrouter because it has genuinely free (":free" suffixed) models,
    # so a fresh deployment can turn AI features on at zero cost. Per-user keys
    # (see UserSettings.settings["llm"]) take priority over the global fallback
    # below; Ollama needs no key at all (local inference).
    LLM_PROVIDER = os.getenv("LLM_PROVIDER", "openrouter")

    # OpenRouter — https://openrouter.ai/keys. OPENROUTER_API_KEY is an optional
    # *global* fallback used when a user hasn't set their own key yet.
    OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
    OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "qwen/qwen-2.5-72b-instruct:free")
    OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")

    # Ollama — local inference, no API key required.
    OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5")

    # LLM network budget. Neither SDK is given a timeout by default, so a hung
    # provider used to pin an `llm` worker until Celery's 600s soft limit fired.
    # Connect is short (a provider that won't answer the handshake is down);
    # the read budget has to cover a long generation, hence the wide gap.
    LLM_CONNECT_TIMEOUT_SECONDS = int(os.getenv("LLM_CONNECT_TIMEOUT_SECONDS", "10"))
    LLM_TIMEOUT_SECONDS = int(os.getenv("LLM_TIMEOUT_SECONDS", "120"))
    # Retries for *transient* LLM failures only (429/5xx/timeout). Permanent
    # errors (400/401/403) are never retried — they cost money and stay broken.
    LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "2"))

    # Fernet key encrypting per-user LLM API keys at rest (UserSettings JSON).
    # If empty, derived from SECRET_KEY (sha256 -> urlsafe base64) so dev/test
    # never need a separate secret — production should still set one explicitly
    # so rotating SECRET_KEY doesn't strand every stored key.
    LLM_ENC_KEY = os.getenv("LLM_ENC_KEY", "")

    # Embeddings / pgvector (Faz 5.4) — provider for semantic search & RAG.
    # Defaults to matching LLM_PROVIDER or openrouter. Model defaults to
    # text-embedding-3-small (1536 dim).
    EMBEDDING_PROVIDER = os.getenv("EMBEDDING_PROVIDER", "")
    EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "text-embedding-3-small")
    EMBEDDING_DIM = int(os.getenv("EMBEDDING_DIM", "1536"))
    EMBEDDING_BASE_URL = os.getenv("EMBEDDING_BASE_URL", "")
    EMBEDDING_API_KEY = os.getenv("EMBEDDING_API_KEY", "")

    # ---- Patent tracking (Faz 8) -------------------------------------------
    # How many weeks of USPTO grants the corpus keeps. The purge and the "N
    # weeks" line in the UI both read this, so they cannot drift apart.
    PATENT_WINDOW_WEEKS = int(os.getenv("PATENT_WINDOW_WEEKS", "3"))
    # Required for the weekly load. There is no keyless route: bulkdata.uspto.gov
    # is retired and the Open Data Portal needs a signed-in USPTO.gov account
    # (MFA) since 18 June 2026. Without it the load is skipped, the purge runs.
    USPTO_ODP_API_KEY = os.getenv("USPTO_ODP_API_KEY", "")
    PATENT_BULK_DIR = os.getenv("PATENT_BULK_DIR", "./data/patent_bulk")
    # Guard against a redirect to something unexpected, not a real
    # expectation: a weekly grant archive is around 100 MB.
    PATENT_MAX_DOWNLOAD_MB = int(os.getenv("PATENT_MAX_DOWNLOAD_MB", "600"))
    # Core CPC prefixes that make a patent "AI". Extended is off by default —
    # G06V/G10L/G06F40 are AI by application rather than by classification.
    PATENT_AI_CPC_CODES = os.getenv("PATENT_AI_CPC_CODES", "G06N")
    PATENT_AI_CPC_EXTENDED = os.getenv("PATENT_AI_CPC_EXTENDED", "")
    # Skip embeddings entirely — full-text search still works.
    PATENT_FTS_ONLY = os.getenv("PATENT_FTS_ONLY", "false").lower() == "true"
    # Cosine distance past which a claim-1 vector is not a match in semantic
    # search. Vector search always returns a nearest neighbour; this floor is
    # what keeps a query with no real match from filling the page with noise.
    # 0.70 is the library's semantic-search value.
    PATENT_SEMANTIC_MAX_DISTANCE = float(os.getenv("PATENT_SEMANTIC_MAX_DISTANCE", "0.70"))

    # Audit log retention — rows older than this many days are purged by the
    # nightly `core.purge_audit_logs` task. 0 disables purging (keep forever).
    AUDIT_RETENTION_DAYS = int(os.getenv("AUDIT_RETENTION_DAYS", "180"))
    # In-app notifications, read or not, purged by `core.purge_notifications`.
    # 0 disables purging (keep forever), same contract as AUDIT_RETENTION_DAYS.
    NOTIFICATION_RETENTION_DAYS = int(os.getenv("NOTIFICATION_RETENTION_DAYS", "180"))

    # ---- Scanning: history, fan-out, feed fetching -------------------------
    # ScanRun rows older than this are purged by `scrape.purge_scan_runs`.
    # 0 disables purging (keep forever), same contract as AUDIT_RETENTION_DAYS.
    SCAN_RUN_RETENTION_DAYS = int(os.getenv("SCAN_RUN_RETENTION_DAYS", "30"))
    # Nightly fan-out spreads users deterministically over this many seconds
    # instead of enqueueing every user at the same instant. Deterministic (not
    # random) so the "next scan at 03:27" we show a user is actually true.
    SCAN_FANOUT_WINDOW_SECONDS = int(os.getenv("SCAN_FANOUT_WINDOW_SECONDS", "1800"))
    # Custom RSS feeds a single user may register. Each active feed costs one
    # HTTP fetch per nightly run, so this is the main per-user cost knob.
    MAX_USER_FEEDS = int(os.getenv("MAX_USER_FEEDS", "50"))
    # YouTube channels a single user may subscribe to. This is only the
    # fallback used when no SystemSettings row exists yet — the effective
    # value is the admin-editable DB setting (see settings/system route).
    # Default is lower than MAX_USER_FEEDS because each channel costs a
    # nightly feed fetch plus, potentially, a transcript download and an LLM
    # summary.
    MAX_USER_CHANNELS = int(os.getenv("MAX_USER_CHANNELS", "10"))
    # Per user, per nightly run: how many newly-ingested videos get a
    # transcript-summarization job queued. One model call per video per user
    # per night is real spend — this keeps a free-tier model's rate limit and
    # a user's token budget sane even for a user with several active channels.
    CHANNEL_SUMMARY_MAX_PER_RUN = int(os.getenv("CHANNEL_SUMMARY_MAX_PER_RUN", "5"))
    # Read timeout (seconds) and hard body cap (bytes) for a feed fetch.
    FEED_FETCH_TIMEOUT = int(os.getenv("FEED_FETCH_TIMEOUT", "15"))
    FEED_FETCH_MAX_BYTES = int(os.getenv("FEED_FETCH_MAX_BYTES", "5242880"))  # 5 MiB
    # SSRF guard escape hatch — only for local development against a feed
    # served from localhost. Never enable in production.
    FEED_ALLOW_PRIVATE_HOSTS = os.getenv("FEED_ALLOW_PRIVATE_HOSTS", "false").lower() == "true"
    # Shared external API budgets. These are per-deployment, enforced through
    # Redis, because the per-user architecture otherwise multiplies each
    # adapter's own client-side throttle by the number of concurrent workers.
    SCRAPE_RATE_ARXIV_PER_MIN = int(os.getenv("SCRAPE_RATE_ARXIV_PER_MIN", "20"))
    SCRAPE_RATE_S2_PER_5MIN = int(os.getenv("SCRAPE_RATE_S2_PER_5MIN", "100"))
    SCRAPE_RATE_PUBMED_PER_SEC = int(os.getenv("SCRAPE_RATE_PUBMED_PER_SEC", "3"))
    SCRAPE_RATE_OPENALEX_PER_SEC = int(os.getenv("SCRAPE_RATE_OPENALEX_PER_SEC", "8"))
    SCRAPE_RATE_CROSSREF_PER_SEC = int(os.getenv("SCRAPE_RATE_CROSSREF_PER_SEC", "5"))
    # These three back external_sources's youtube/github/web adapters — added
    # here so they're actually tunable; previously they only ever hit the
    # `_cfg` fallback in ratelimit.py because no BaseConfig/.env.example entry
    # defined them.
    SCRAPE_RATE_WEB_PER_MIN = int(os.getenv("SCRAPE_RATE_WEB_PER_MIN", "30"))
    SCRAPE_RATE_YOUTUBE_PER_MIN = int(os.getenv("SCRAPE_RATE_YOUTUBE_PER_MIN", "30"))
    SCRAPE_RATE_GITHUB_PER_MIN = int(os.getenv("SCRAPE_RATE_GITHUB_PER_MIN", "30"))
    # yt-dlp transcript fetches (youtube_channel_source.fetch_transcript) —
    # a separate bucket from SCRAPE_RATE_YOUTUBE_PER_MIN (external_sources's
    # video *search*): one video summary per new upload, not a search call.
    SCRAPE_RATE_YT_CHANNEL_PER_MIN = int(os.getenv("SCRAPE_RATE_YT_CHANNEL_PER_MIN", "30"))
    # Patent sources (Faz 5.2). EPO publishes no per-second figure, only the
    # weekly 4 GB tier and a fair-use clause, so the per-minute shape here is
    # conservative and the real ceiling is the byte budget below.
    SCRAPE_RATE_EPO_OPS_PER_MIN = int(os.getenv("SCRAPE_RATE_EPO_OPS_PER_MIN", "10"))
    SCRAPE_RATE_PATENTSVIEW_PER_MIN = int(os.getenv("SCRAPE_RATE_PATENTSVIEW_PER_MIN", "45"))
    # Per-host ceiling for the general page scraper (Faz 5.2). Unlike the
    # buckets above this one is not a published API quota — it is politeness
    # toward a site that never agreed to be crawled, so it starts low. A
    # `Crawl-delay` in robots.txt tightens it further but can never loosen it
    # (`robots.host_slot`).
    SCRAPE_RATE_HOST_PER_MIN = int(os.getenv("SCRAPE_RATE_HOST_PER_MIN", "10"))

    # Cumulative weekly budgets (Faz 5.1 — Postgres, fail-closed). Unlike the
    # rate limits above, 0 means unmetered. EPO's free tier is 4 GB/week; the
    # default here leaves headroom rather than claiming the whole allowance,
    # because the same key may be shared with another tool.
    SCRAPE_QUOTA_EPO_OPS_WEEKLY_BYTES = int(
        os.getenv("SCRAPE_QUOTA_EPO_OPS_WEEKLY_BYTES", str(3 * 1024**3))
    )
    SCRAPE_QUOTA_PATENTSVIEW_WEEKLY = int(os.getenv("SCRAPE_QUOTA_PATENTSVIEW_WEEKLY", "0"))
    # Scopus (Faz 5.4). Elsevier's documented weekly allowance is 20.000
    # search requests; the default leaves headroom because the same key is
    # typically shared with other institutional tooling.
    SCRAPE_RATE_SCOPUS_PER_SEC = int(os.getenv("SCRAPE_RATE_SCOPUS_PER_SEC", "9"))
    SCRAPE_QUOTA_SCOPUS_WEEKLY = int(os.getenv("SCRAPE_QUOTA_SCOPUS_WEEKLY", "15000"))

    # Redis cache for RBAC permission sets (see app/core/cache.py). Purely an
    # optimisation: with CACHE_ENABLED=false, or Redis unreachable, everything
    # reads through to Postgres.
    REDIS_URL = _REDIS_URL
    CACHE_ENABLED = os.getenv("CACHE_ENABLED", "true").lower() == "true"
    CACHE_TTL = int(os.getenv("CACHE_TTL", "300"))  # seconds

    # Observability (see app/core/observability.py). Both fully optional:
    # empty SENTRY_DSN = no Sentry; METRICS_ENABLED=false = no /metrics.
    SENTRY_DSN = os.getenv("SENTRY_DSN", "")
    SENTRY_TRACES_SAMPLE_RATE = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.0"))
    METRICS_ENABLED = os.getenv("METRICS_ENABLED", "false").lower() == "true"

    # API v1 — JWT bearer auth for the JSON API under /api/v1.
    # JWT_SECRET_KEY is resolved at runtime with a fallback to SECRET_KEY (see
    # app/api/v1/tokens.py), so leaving it empty still works out of the box;
    # set it to rotate API tokens independently of the session cookie key.
    JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", "")
    JWT_ALGORITHM = "HS256"
    JWT_ISSUER = os.getenv("JWT_ISSUER", "scrapemind")
    JWT_ACCESS_TTL = int(os.getenv("JWT_ACCESS_TTL", "900"))  # access token: 15 min
    JWT_REFRESH_TTL = int(os.getenv("JWT_REFRESH_TTL", "2592000"))  # refresh token: 30 days


class DevelopmentConfig(BaseConfig):
    DEBUG = True
    SQLALCHEMY_DATABASE_URI = os.getenv(
        "DATABASE_URL", "postgresql://scrapemind:scrapemind@localhost:5432/scrapemind"
    )
    SESSION_COOKIE_SECURE = False


class ProductionConfig(BaseConfig):
    DEBUG = False
    # Lazy-read so that just importing the module (e.g. during CI's lint/test
    # phases where FLASK_ENV=testing and only TEST_DATABASE_URL is set) doesn't
    # crash with KeyError. Production deployments must export DATABASE_URL —
    # SQLAlchemy will surface a clear connection error if it's empty.
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL", "")
    SESSION_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE = True
    # One nginx, as deployed in docs/DEPLOYMENT.md §3.
    PROXY_FIX_HOPS = int(os.getenv("PROXY_FIX_HOPS", "1"))


class TestingConfig(BaseConfig):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = os.getenv(
        "TEST_DATABASE_URL", "postgresql://scrapemind:scrapemind@localhost:5432/scrapemind_test"
    )
    WTF_CSRF_ENABLED = False
    SECRET_KEY = "test-secret-key"  # noqa: S105
    # Run Celery tasks inline so tests don't need a worker process.
    CELERY_TASK_ALWAYS_EAGER = True
    CELERY_TASK_EAGER_PROPAGATES = True
    # Disable rate limiting in tests — otherwise repeated hits to limited
    # endpoints (e.g. /api/v1/auth/token) accumulate across tests and 429.
    RATELIMIT_ENABLED = False
    # CI has no Redis service, and a cache would make permission assertions
    # depend on eviction timing. Cache behaviour is tested explicitly with a
    # fake client instead (tests/core/test_cache.py).
    CACHE_ENABLED = False
    # CI has no outbound network, so a DNS-resolving SSRF guard would reject
    # every fixture URL. The guard is tested directly instead (it takes the
    # flag as an explicit argument), and the tests that assert rejection flip
    # this back to False with literal-IP URLs that need no resolution.
    FEED_ALLOW_PRIVATE_HOSTS = True
    # Point the lock/rate-limit Redis at a closed port so `_lock_client()`
    # fails open, same reasoning as CACHE_ENABLED=False above. A live Redis
    # here makes tests order-dependent: the test DB is recreated each session
    # so user ids restart at 1, but a 900s per-user lock from the previous run
    # is still in Redis and would silently skip the next run's scan. Lock
    # behaviour is asserted directly by stubbing acquire_scrape_lock instead.
    REDIS_URL = "redis://127.0.0.1:1/0"
    CELERY_BROKER_URL = "redis://127.0.0.1:1/0"
    CELERY_RESULT_BACKEND = "redis://127.0.0.1:1/0"


_config_map = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}


def get_config() -> type[BaseConfig]:
    env = os.getenv("FLASK_ENV", "development")
    return _config_map.get(env, DevelopmentConfig)
