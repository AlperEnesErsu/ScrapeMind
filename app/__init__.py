import structlog
from flask import Flask, has_request_context
from flask_babel import lazy_gettext

from app.config import get_config
from app.extensions import babel, csrf, db, limiter, login_manager, mail, migrate, oauth

logger = structlog.get_logger()


def create_app() -> Flask:
    # Imported for its side effect: registers all SQLAlchemy models before init.
    # Not `import app.core.models`, which binds the local name `app` to the
    # package -- the next line then rebinds it to the Flask instance, and mypy
    # typed `app` as a module for the rest of the function (17 errors).
    from app.core import models as _core_models  # noqa: F401
    from app.modules import discover_and_register_models

    discover_and_register_models()

    app = Flask(__name__, template_folder="core/templates", static_folder="core/static")
    app.config.from_object(get_config())
    _validate_production_config(app)
    _ensure_translations_compiled()

    from app.core.audit.labels import humanize_action
    from app.core.ui.splash import pop_splash

    app.jinja_env.globals["humanize_action"] = humanize_action
    # Reads *and clears* a session flag, so it belongs to `base.html` alone --
    # see app/core/ui/splash.py for why the pop lives in the template.
    app.jinja_env.globals["pop_splash"] = pop_splash

    _apply_proxy_fix(app)
    _init_extensions(app)
    _init_logging(app)
    _init_observability(app)
    _init_celery(app)
    _register_blueprints(app)
    _register_session_guard(app)
    _register_context_processors(app)
    _register_error_handlers(app)
    _register_security_headers(app)

    # Plugin discovery runs AFTER extensions so db is ready.
    # Migrations must have run before this point — see wsgi.py / entrypoint.sh.
    # During `flask db init/migrate` the tables don't exist yet; we skip silently.
    with app.app_context():
        from sqlalchemy import inspect as sa_inspect

        from app.modules import discover_and_sync_modules

        inspector = sa_inspect(db.engine)
        if inspector.has_table("modules"):
            discover_and_sync_modules()
        else:
            logger.warning(
                "plugin_discovery_skipped",
                reason="modules table not found — run flask db upgrade first",
            )

    return app


def _ensure_translations_compiled() -> None:
    """Compile stale translation catalogs, outside production only.

    .mo files are build output and are not committed. The Docker image compiles
    them at build time; a local server started any other way than
    `development.bat` -- `flask run`, an IDE, a preview config -- would find
    none, and Flask-Babel does not fail on a missing catalog: it silently serves
    every page in English. Compiling here removes that failure instead of
    documenting it.

    Production is skipped: the image's catalogs are compiled at build time, and
    a production app should not be writing into its own code directory at
    start-up. Never fatal -- an untranslated page beats an app that will not start.
    """
    import os

    if os.getenv("FLASK_ENV") == "production":
        return
    try:
        from app.core.i18n.catalogs import compile_catalogs

        written = compile_catalogs()
        if written:
            logger.info("translations_compiled", catalogs=[p.parent.parent.name for p in written])
    except Exception:  # noqa: BLE001 - see docstring: never block start-up
        logger.warning("translations_compile_failed", exc_info=True)


_MIN_SECRET_LENGTH = 32
# Values that appear in this repository or its docs. Anything published here
# is public, so it cannot sign a production session.
_PUBLIC_SECRETS = frozenset(
    {"change-me-in-production", "ci-secret", "test-secret-key", "dev", "secret", "changeme"}
)


def _secret_weakness(value: str) -> str | None:
    """Why `value` cannot be a production secret, or None if it can."""
    if value.strip().lower() in _PUBLIC_SECRETS:
        return "is a placeholder published in this repository"
    if len(value) < _MIN_SECRET_LENGTH:
        return f"is shorter than {_MIN_SECRET_LENGTH} characters"
    return None


def _validate_production_config(app: Flask) -> None:
    """Fail fast in production if security-critical config is empty.

    The configs deliberately fall back to empty strings so importing the
    module during CI/alembic doesn't crash. That's fine for dev/test, but a
    production process booting with an empty SECRET_KEY (forgeable sessions)
    or DATABASE_URL must not start silently — refuse loudly instead.
    """
    import os

    if os.getenv("FLASK_ENV") != "production":
        return
    missing = []
    if not app.config.get("SECRET_KEY"):
        missing.append("SECRET_KEY")
    if not app.config.get("SQLALCHEMY_DATABASE_URI"):
        missing.append("DATABASE_URL")
    if missing:
        raise RuntimeError(
            "Production start-up aborted — missing required config: "
            f"{', '.join(missing)}. Set them in the environment before launching."
        )

    # A non-empty key is not the same as a secret one. `.env.example` ships
    # `change-me-in-production` in a public repository, so a deployment that
    # copied it signs sessions with a key anyone can read -- and the empty
    # check above passes it. Length catches the hand-typed rest; DEPLOYMENT.md
    # already tells operators to use `secrets.token_hex(32)` (64 chars).
    # JWT_SECRET_KEY may stay empty (it falls back to SECRET_KEY), but a set
    # one is held to the same rule.
    for name in ("SECRET_KEY", "JWT_SECRET_KEY"):
        value = str(app.config.get(name) or "")
        if name == "JWT_SECRET_KEY" and not value:
            continue
        weakness = _secret_weakness(value)
        if weakness:
            raise RuntimeError(
                f"Production start-up aborted — {name} {weakness}. Generate one with "
                'python -c "import secrets; print(secrets.token_hex(32))"'
            )

    # In-memory rate limiting is per *process*, and production runs gunicorn
    # with four workers plus separate worker and beat containers. Every limit
    # silently becomes four times looser and resets on each restart -- and the
    # endpoint that matters is the login form.
    #
    # This refuses to boot rather than warning, for the same reason the checks
    # above do: a warning in a start-up log is a thing nobody reads until they
    # are already looking for why the brute-force protection did not hold.
    storage = str(app.config.get("RATELIMIT_STORAGE_URI") or "")
    if app.config.get("RATELIMIT_ENABLED", True) and storage.startswith("memory:"):
        raise RuntimeError(
            "Production start-up aborted — RATELIMIT_STORAGE_URI is in-memory "
            f"({storage!r}), which counts per process and resets on restart. "
            "Point it at the Redis already in the stack, e.g. "
            "RATELIMIT_STORAGE_URI=redis://redis:6379/1"
        )


def _register_oauth_providers(app: Flask) -> list[str]:
    """Register the OAuth clients that are configured. Returns their names.

    Nothing called `register()` before this. The strategy classes defining it
    were imported by nothing, so authlib held no clients, `getattr(oauth,
    "google", None)` returned None, and every OAuth login ended at "Unknown
    OAuth provider" -- while the login page offered both buttons. The feature
    had never worked.

    Registration is conditional on the credentials being present, which also
    settles what to do about the buttons without anyone having to decide
    whether this project wants OAuth: set the environment variables and the
    provider appears, leave them empty and it does not. The template reads
    `oauth_providers` from the context processor below rather than guessing.

    `server_metadata_url` is fetched lazily by authlib on first use, so this
    costs no network at start-up.
    """
    from app.core.auth.strategies.oauth_google import GoogleOAuthStrategy
    from app.core.auth.strategies.oauth_microsoft import MicrosoftOAuthStrategy

    # Each provider carries its own registrar rather than being looked up in a
    # dict of classes: a dict collapses both to `type[AuthStrategy]`, and
    # `register_client` lives on the concrete classes, not on the ABC.
    providers = (
        ("google", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", GoogleOAuthStrategy.register_client),
        (
            "microsoft",
            "MICROSOFT_CLIENT_ID",
            "MICROSOFT_CLIENT_SECRET",
            MicrosoftOAuthStrategy.register_client,
        ),
    )
    registered: list[str] = []

    for name, id_key, secret_key, register_client in providers:
        if not (app.config.get(id_key) and app.config.get(secret_key)):
            continue
        try:
            register_client(app)
        except Exception:  # noqa: BLE001 — one bad provider must not stop boot
            logger = structlog.get_logger()
            logger.warning("oauth_provider_registration_failed", provider=name)
            continue
        registered.append(name)

    app.config["OAUTH_PROVIDERS"] = registered

    @app.context_processor
    def _expose_oauth_providers():
        return {"oauth_providers": registered}

    return registered


#: Every script this app loads: its own static files (core and module
#: blueprints alike are same-origin), Bootstrap from base.html, and vis-data +
#: vis-network, which the citation graph loads on demand, and KaTeX + its
#: auto-render extension on the pages that show abstracts (scrape/_math_js.html).
#: Adding a CDN script means adding its package@version path here -- the
#: report-only log will say so first.
SCRIPT_SRC = (
    "script-src 'self' "
    "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/ "
    "https://cdn.jsdelivr.net/npm/vis-data@7.1.9/ "
    "https://cdn.jsdelivr.net/npm/vis-network@9.1.9/ "
    "https://cdn.jsdelivr.net/npm/katex@0.16.11/"
)

#: Every stylesheet: theme.css, the IBM Plex stylesheet theme.css @imports from
#: Google Fonts (one exact path; the font files it points at are governed by
#: font-src, which is not set), Bootstrap and its icon font from base.html, and
#: vis-network's own stylesheet, and KaTeX's (whose woff2 files come from the
#: same katex@ path, again under the unset font-src). No 'unsafe-inline' -- the
#: templates carry no style attributes (test_csp_readiness.py), htmx's injected
#: indicator <style> is switched off in base.html, and the citation graph uses
#: vis-network's "peer" build, because the "standalone" one injects <style> as
#: it loads. Setting element.style from JavaScript is not governed by
#: style-src, which is why KaTeX's rendered output needs no exception: it builds
#: its nodes with createElement and sets their sizes through the CSSOM.
STYLE_SRC = (
    "style-src 'self' "
    "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/ "
    "https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/ "
    "https://cdn.jsdelivr.net/npm/vis-network@9.1.9/ "
    "https://cdn.jsdelivr.net/npm/katex@0.16.11/ "
    "https://fonts.googleapis.com/css2"
)


def _register_security_headers(app: Flask) -> None:
    """Headers the app was serving none of.

    In the app rather than in nginx on purpose. The nginx config lives in
    docs/DEPLOYMENT.md, not in version control, so it is a thing each new
    server gets by being retyped correctly -- and the one that is retyped
    wrong is silent. These travel with the code.

    `setdefault`, so a proxy that already sets one wins: a deployment that
    does harden nginx should not end up with two conflicting policies.

    **Referrer-Policy is the one that matters most here.** This app links out
    to publishers from every paper card. Under the browser default the full
    referring URL goes with the click, and this app's URLs carry the user's
    own search: `/library/search?q=...`. `strict-origin-when-cross-origin`
    sends the origin alone off-site and keeps the path internally.

    **HSTS is conditional on `SESSION_COOKIE_SECURE`**, which is the same
    thing as "we are behind TLS". Sending it over plain HTTP in development
    would pin the browser to HTTPS for that host for a year, and `localhost`
    is a host shared with every other project on the machine -- the kind of
    breakage that outlives the session that caused it.

    **`script-src` ships report-only first.** The templates no longer carry
    inline `<script>`, inline event handlers or `hx-on` (tests/core/
    test_csp_readiness.py holds all three at zero), so the directive needs no
    `'unsafe-inline'` and no `'unsafe-eval'`. Until `CSP_ENFORCE_SCRIPT_SRC`
    is set it goes out in `Content-Security-Policy-Report-Only`, and browsers
    post what it *would* have blocked to /csp-report. The two CDN sources are
    pinned to package and version: a bare `https://cdn.jsdelivr.net` would
    allow every package on npm, which is a bypass rather than a policy.

    `style-src` follows the same path a step behind, under its own flag
    (`CSP_ENFORCE_STYLE_SRC`), so the two can be enforced one at a time:
    whichever is not yet enforced stays in the report-only header.

    What is here costs nothing and closes real holes, so it ships now rather
    than waiting for that cleanup (PRELAUNCH Y4):

    * `base-uri 'self'` — an injected `<base>` cannot re-point every relative
      URL on the page.
    * `object-src 'none'` — there are no `<object>`/`<embed>` elements, so
      this is free.
    * `frame-ancestors 'none'` — the modern X-Frame-Options, and the one
      browsers still act on. Both are sent; they agree.
    * `form-action 'self'` — every form in this app posts to its own origin,
      so an injected form cannot exfiltrate a submission.
    """

    baseline = "base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'"
    report = "report-uri /csp-report"

    @app.after_request
    def _security_headers(response):
        enforced, trial = [baseline], []
        for flag, directive in (
            ("CSP_ENFORCE_SCRIPT_SRC", SCRIPT_SRC),
            ("CSP_ENFORCE_STYLE_SRC", STYLE_SRC),
        ):
            (enforced if app.config.get(flag) else trial).append(directive)
        if len(enforced) > 1:
            enforced.append(report)
        response.headers.setdefault("Content-Security-Policy", "; ".join(enforced))
        if trial:
            response.headers.setdefault(
                "Content-Security-Policy-Report-Only", "; ".join([*trial, report])
            )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        # DENY rather than SAMEORIGIN: nothing in this app frames itself.
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=(), payment=()"
        )
        if app.config.get("SESSION_COOKIE_SECURE"):
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response


def _apply_proxy_fix(app: Flask) -> None:
    """Read X-Forwarded-* when a reverse proxy is declared in front.

    nginx already sends these (docs/DEPLOYMENT.md §3) and Flask ignored all of
    them, which broke two things quietly:

    * `request.remote_addr` was the proxy on every request, so the
      `10 per minute` limit on `/auth/login` was not per client -- it was one
      bucket for the entire site. Brute-force protection stopped existing, and
      a single attacker could lock everyone else out by exhausting it.
    * `request.is_secure` was False, so `url_for(..., _external=True)` built
      `http://` links. Password-reset emails carried them.

    Applied before `_init_extensions` because Flask-Limiter resolves the client
    address through the WSGI environment, and the middleware has to be wrapping
    it by the time the limiter is bound.

    Off unless `PROXY_FIX_HOPS` says otherwise -- see the config for why the
    number errs low.
    """
    hops = int(app.config.get("PROXY_FIX_HOPS", 0) or 0)
    if hops <= 0:
        return

    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
        app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops, x_port=0, x_prefix=0
    )


def _init_extensions(app: Flask) -> None:
    db.init_app(app)

    migrate.init_app(app, db)
    login_manager.init_app(app)
    oauth.init_app(app)
    _register_oauth_providers(app)
    csrf.init_app(app)
    limiter.init_app(app)

    mail.init_app(app)
    login_manager.login_view = "auth.login"
    # Flask-Login's default is a plain English string, shown as-is to a
    # Turkish interface; lazy so it resolves in the visitor's locale.
    login_manager.login_message = lazy_gettext("Please log in to access this page.")
    login_manager.login_message_category = "warning"

    from app.core.i18n.utils import init_babel

    init_babel(app, babel)


def _init_observability(app: Flask) -> None:
    """Sentry + /metrics — both inert unless configured. See core/observability."""
    from app.core.observability import init_observability

    init_observability(app)


def _init_celery(app: Flask) -> None:
    """Bind the singleton Celery app to this Flask app (idempotent)."""
    from app.tasks import init_celery

    init_celery(app)


def _init_logging(app: Flask) -> None:
    # Dev / testing: human-readable console renderer.
    # Anywhere else (production, staging): JSON renderer for log aggregators.
    renderer = (
        structlog.dev.ConsoleRenderer()
        if app.debug or app.testing
        else structlog.processors.JSONRenderer()
    )
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            renderer,
        ]
    )


def _register_session_guard(app: Flask) -> None:
    """Her istekte session key geçerliliğini kontrol eder."""

    from flask import g, redirect, url_for
    from flask_login import user_loaded_from_cookie

    # weak=False: nothing else holds a reference to this function.
    @user_loaded_from_cookie.connect_via(app, weak=False)
    def _note_remember_cookie(_sender, **_extra):
        g.restored_from_remember_cookie = True

    @app.before_request
    def _check_session():
        from flask_login import current_user, logout_user

        if not current_user.is_authenticated:
            return
        from app.core.sessions.service import get_current_key, touch_session

        key = get_current_key()
        if key is None:
            # Flask-Login's remember cookies hold only a user id, so they
            # outlived password resets, "sign out" and admin locks. They are no
            # longer issued; refuse the ones still in browsers (logout_user
            # also clears the cookie).
            if g.get("restored_from_remember_cookie"):
                logout_user()
                return redirect(url_for("auth.login"))
            return
        record = touch_session(key, expected_user_id=current_user.id)
        if record is None:
            # Oturum revoke edilmiş
            logout_user()
            return redirect(url_for("auth.login"))


def _register_context_processors(app: Flask) -> None:
    from flask_login import current_user

    @app.context_processor
    def inject_menu() -> dict:
        """Inject menu_nodes and current_user_permissions into templates.

        Context processors run for *every* `render_template`, including ones
        with no request behind them -- a template-backed email sent from a
        Celery task is the case that matters here. Outside a request
        `current_user` is None rather than an anonymous user, so reaching for
        `.is_authenticated` raised AttributeError and took the render with it.

        There is no user to build a menu for in that situation, and an email
        has no sidebar, so the empty answer is the correct one rather than a
        fallback. Today only `send_password_reset` and `send_email_verification`
        render templates and both run inside a request; this is here so the
        first task that renders one does not rediscover it the way the saved
        searches did.
        """
        if has_request_context() and current_user.is_authenticated:
            from app.core.menu.builder import build_menu_for_user
            from app.core.rbac.service import get_user_permissions

            # We catch broadly here because this runs on every authenticated
            # request — if the menu/perm layer is broken, we'd rather degrade
            # to "no sidebar / no perms" than serve a 500. But always log the
            # traceback so the breakage is visible.
            try:
                nodes = build_menu_for_user(current_user)
            except Exception:
                logger.exception("menu_build_failed", user_id=current_user.id)
                nodes = []
            try:
                perms = get_user_permissions(current_user)
            except Exception:
                logger.exception("permission_load_failed", user_id=current_user.id)
                perms = frozenset()
            return {"menu_nodes": nodes, "current_user_permissions": perms}
        return {"menu_nodes": [], "current_user_permissions": frozenset()}

    @app.context_processor
    def inject_health_probe() -> dict:
        """Expose `system_health` as a callable, not a computed value.

        The sidebar status panel is admin-only, so this must not cost anything
        for the users who never see it — passing the function lets the template
        call it *inside* the permission guard. It runs at most once per render.
        """
        from app.core.health import system_health

        return {"system_health": system_health}

    # Note: there used to be an `inject_active_sources` context processor here
    # exposing the *deployment's* enabled sources. Its only consumer was the
    # scraper widget, which needs this user's effective set instead — a source
    # they muted must not be advertised as one that will be scanned. That now
    # comes from `scrape.service.scan_status_context` via `_widget_ctx()`.


def _register_blueprints(app: Flask) -> None:
    from app.api.v1 import api_v1_bp
    from app.core.audit.routes import audit_bp
    from app.core.auth import auth_bp
    from app.core.csp_report import csp_report_bp
    from app.core.favicon import favicon_bp
    from app.core.menu.routes import menu_bp
    from app.core.rbac.routes import rbac_bp
    from app.core.search.routes import search_bp
    from app.core.settings.routes import settings_bp
    from app.core.tasks_admin.routes import tasks_admin_bp
    from app.core.users.routes import users_bp
    from app.modules.academic import academic_bp
    from app.modules.dashboard import dashboard_bp
    from app.modules.patent.routes import patent_bp
    from app.modules.scrape.alert_routes import alerts_bp
    from app.modules.scrape.library_routes import library_bp
    from app.modules.scrape.routes import scrape_bp

    app.register_blueprint(auth_bp, url_prefix="/auth")
    app.register_blueprint(rbac_bp, url_prefix="/admin/rbac")
    app.register_blueprint(menu_bp, url_prefix="/admin/menu")
    app.register_blueprint(users_bp, url_prefix="/admin/users")
    app.register_blueprint(tasks_admin_bp, url_prefix="/admin/tasks")
    app.register_blueprint(settings_bp, url_prefix="/settings")
    app.register_blueprint(audit_bp, url_prefix="/admin/audit")
    app.register_blueprint(scrape_bp, url_prefix="/papers")
    app.register_blueprint(library_bp, url_prefix="/library")
    app.register_blueprint(alerts_bp, url_prefix="/library")
    app.register_blueprint(academic_bp, url_prefix="/academic")
    app.register_blueprint(patent_bp, url_prefix="/patents")
    app.register_blueprint(search_bp, url_prefix="/")
    app.register_blueprint(dashboard_bp, url_prefix="/")

    # JSON API — token auth, so exempt from the session-cookie CSRF guard.
    app.register_blueprint(api_v1_bp, url_prefix="/api/v1")
    csrf.exempt(api_v1_bp)

    # Browsers post CSP violation reports without a CSRF token; the endpoint
    # takes no action beyond logging and is rate limited instead.
    app.register_blueprint(csp_report_bp)
    csrf.exempt(csp_report_bp)

    app.register_blueprint(favicon_bp)


def _register_error_handlers(app: Flask) -> None:
    from flask import abort, jsonify, render_template, request
    from sqlalchemy.exc import DataError

    def _wants_json() -> bool:
        return request.path.startswith("/api/")

    @app.before_request
    def _refuse_nul_characters():
        """Postgres text cannot hold NUL, so one in a search box was a 500.

        Only form and query values: a file upload is bytes and may hold them.
        """
        if any("\x00" in value for value in request.values.values()):
            abort(400)

    @app.errorhandler(400)
    def bad_request(e):
        if _wants_json():
            return jsonify({"error": {"code": "bad_request", "message": "Bad request."}}), 400
        return e

    @app.errorhandler(DataError)
    def value_out_of_range(e):
        """The database refused a value: ?page=99999999999999999999, or text
        longer than its column. The request is wrong, not the server. Logged,
        because a form reaching this is missing a validator.
        """
        db.session.rollback()
        logger.warning("value_refused_by_database", path=request.path, error=str(e.orig))
        if _wants_json():
            return jsonify({"error": {"code": "bad_request", "message": "Bad request."}}), 400
        return render_template("errors/404.html"), 400

    @app.errorhandler(403)
    def forbidden(e):
        if _wants_json():
            return jsonify({"error": {"code": "forbidden", "message": "Forbidden."}}), 403
        return render_template("errors/403.html"), 403

    @app.errorhandler(404)
    def not_found(e):
        if _wants_json():
            return jsonify({"error": {"code": "not_found", "message": "Resource not found."}}), 404
        return render_template("errors/404.html"), 404

    @app.errorhandler(405)
    def method_not_allowed(e):
        if _wants_json():
            return (
                jsonify(
                    {"error": {"code": "method_not_allowed", "message": "Method not allowed."}}
                ),
                405,
            )
        return render_template("errors/404.html"), 405

    @app.errorhandler(413)
    def payload_too_large(e):
        """A body over MAX_CONTENT_LENGTH.

        Plain 413 with no page for HTMX: the request came from a form swap,
        and app.js turns the status into a toast the user can act on. A full
        error page swapped into a tab would be worse than no answer.
        """
        if _wants_json():
            return (
                jsonify({"error": {"code": "payload_too_large", "message": "Request too large."}}),
                413,
            )
        if request.headers.get("HX-Request"):
            return "", 413
        return render_template("errors/413.html"), 413

    @app.errorhandler(500)
    def server_error(e):
        if _wants_json():
            return jsonify({"error": {"code": "server_error", "message": "Internal error."}}), 500
        return render_template("errors/500.html"), 500
