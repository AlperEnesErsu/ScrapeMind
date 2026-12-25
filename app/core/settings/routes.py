from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_babel import gettext as _
from flask_login import current_user, login_required

from app.core.audit.middleware import log_action
from app.core.auth.forms import EnableTotpForm, TotpCodeForm
from app.core.auth.totp_service import (
    consume_recovery_code,
    disable_totp,
    enable_totp,
    generate_secret,
    provisioning_uri,
    qr_data_uri,
    regenerate_recovery_codes,
    verify_totp,
)
from app.core.settings.forms import (
    EmailChangeForm,
    PasswordChangeForm,
    PersonalInfoForm,
    PreferencesForm,
)
from app.core.settings.service import (
    change_password,
    get_digest_pref,
    update_email,
    update_personal_info,
    update_preferences,
)
from app.core.settings.tab_registry import (
    ACCOUNT_PAGE,
    WORKSPACE_PAGE,
    get_extra_ctx_builder,
    is_registered,
    page_of,
    tabs_for,
    workspace_title,
)
from app.extensions import db, limiter

settings_bp = Blueprint("settings", __name__)


def _is_htmx() -> bool:
    return request.headers.get("HX-Request") == "true"


def _render_tab(tab: str, **ctx):
    template = f"settings/_tab_{tab}.html"
    return render_template(template, active_tab=tab, **ctx)


# ------------------------------------------------------------------ #
# Core tab context builders
# ------------------------------------------------------------------ #


def _personal_ctx():
    form = PersonalInfoForm(obj=current_user)
    return {"form": form}


def _email_ctx():
    form = EmailChangeForm()
    if request.method == "GET":
        form.email.data = current_user.email
    return {"form": form}


def _password_ctx():
    return {"form": PasswordChangeForm()}


def _prefs_ctx():
    form = PreferencesForm()
    if request.method == "GET":
        form.locale.data = current_user.locale
        form.timezone.data = current_user.timezone
        form.digest.data = get_digest_pref(current_user)
    return {"form": form}


def _oauth_ctx():
    return {"accounts": current_user.oauth_accounts}


def _account_ctx():
    return {"user": current_user}


def _sessions_ctx():
    from app.core.sessions.service import get_current_key, list_sessions

    return {
        "sessions": list_sessions(current_user),
        "current_session_key": get_current_key(),
    }


# Setup wizard secret lives in the Flask session — survives the GET/POST
# round-trip without persisting an unconfirmed secret to the DB.
_SECURITY_PENDING_SECRET = "pending_totp_secret"
_SECURITY_FRESH_CODES = "fresh_recovery_codes"  # short-lived flash channel


def _security_ctx():
    """Build the Security tab context.

    Three rendering modes coexist on the same tab:
      * 2FA off, no setup in progress → "Enable 2FA" button
      * Setup in progress (secret in session)  → show QR + confirm form
      * 2FA on → "Disable" + "Regenerate recovery codes" + remaining-codes counter
    """
    pending_secret = session.get(_SECURITY_PENDING_SECRET)
    fresh_codes = session.pop(_SECURITY_FRESH_CODES, None)
    ctx: dict = {
        "is_totp_enabled": current_user.is_totp_enabled,
        "enable_form": EnableTotpForm(),
        "verify_form": TotpCodeForm(),
        "fresh_recovery_codes": fresh_codes,
        "remaining_recovery_codes": len(current_user.totp_recovery_codes or []),
    }
    if pending_secret and not current_user.is_totp_enabled:
        ctx["setup_secret"] = pending_secret
        ctx["setup_qr"] = qr_data_uri(
            provisioning_uri(pending_secret, current_user.email or current_user.username)
        )
    return ctx


_CORE_CTX_BUILDERS = {
    "personal": _personal_ctx,
    "email": _email_ctx,
    "password": _password_ctx,
    "security": _security_ctx,
    "prefs": _prefs_ctx,
    "oauth": _oauth_ctx,
    "sessions": _sessions_ctx,
    "account": _account_ctx,
}


def _get_ctx(tab: str) -> dict:
    """Resolve context builder — core first, then module-registered extras."""
    if tab in _CORE_CTX_BUILDERS:
        return _CORE_CTX_BUILDERS[tab]()
    builder = get_extra_ctx_builder(tab)
    if builder:
        return builder()
    return {}


# ------------------------------------------------------------------ #
# Routes
# ------------------------------------------------------------------ #


#: page -> (endpoint, heading msgid, heading icon)
_PAGES = {
    ACCOUNT_PAGE: ("settings.profile", "Profile", "bi-person-circle"),
    WORKSPACE_PAGE: ("settings.workspace", None, "bi-gear"),
}


def _settings_page(page: str):
    """Render one settings page, or send a tab to the page it belongs to.

    The redirect is what keeps old links working: every `?tab=ai` bookmark,
    email and template link was written when all tabs shared /settings/profile.
    """
    tabs = tabs_for(page)
    requested = request.args.get("tab")
    home = page_of(requested) if requested else None
    if home is not None and home != page:
        return redirect(url_for(_PAGES[home][0], tab=requested))
    if not tabs:
        # A core-only install registers no workspace tabs; there is no page.
        return redirect(url_for("settings.profile"))
    codes = [code for code, _icon, _label in tabs]
    tab = requested if requested in codes else codes[0]

    endpoint, title, icon = _PAGES[page]
    return render_template(
        "settings/profile.html",
        active_tab=tab,
        profile_tabs=tabs,
        page_endpoint=endpoint,
        page_title=title or workspace_title(),
        page_icon=icon,
        **_get_ctx(tab),
    )


@settings_bp.route("/profile")
@login_required
def profile():
    return _settings_page(ACCOUNT_PAGE)


@settings_bp.route("/workspace")
@login_required
def workspace():
    return _settings_page(WORKSPACE_PAGE)


@settings_bp.route("/profile/tabs/<tab>", methods=["GET"])
@login_required
def profile_tab(tab: str):
    if not is_registered(tab):
        abort(404)
    ctx = _get_ctx(tab)
    return _render_tab(tab, **ctx)


# ------------------------------------------------------------------ #
# Core tab POST handlers
# ------------------------------------------------------------------ #


@settings_bp.route("/profile/personal", methods=["POST"])
@login_required
def submit_personal():
    form = PersonalInfoForm()
    if form.validate_on_submit():
        from app.core.settings.avatar_service import (
            delete_avatar_file,
            is_local_avatar,
            save_avatar,
        )

        # An uploaded file wins over the URL field — we re-encode it and point
        # avatar_url at the served copy.
        old_avatar = current_user.avatar_url
        avatar_url = form.avatar_url.data
        upload = form.avatar_file.data
        if upload and getattr(upload, "filename", ""):
            rel_url, err = save_avatar(current_user, upload)
            if err:
                return _render_tab("personal", form=form, flash_msg=_(err), flash_kind="danger")
            avatar_url = rel_url

        update_personal_info(current_user, form.full_name.data, avatar_url)
        # If the user replaced a locally-uploaded avatar with an external URL
        # (or cleared it), the old file on disk is now orphaned — drop it.
        if is_local_avatar(old_avatar) and not is_local_avatar(avatar_url):
            delete_avatar_file(current_user)
        log_action("user.update_personal", entity_type="user", entity_id=current_user.id)
        return _render_tab(
            "personal", flash_msg=_("Profile updated."), flash_kind="success", **_personal_ctx()
        )
    return _render_tab(
        "personal", form=form, flash_msg=_("Please correct the errors below."), flash_kind="danger"
    )


@settings_bp.route("/profile/email", methods=["POST"])
@login_required
def submit_email():
    form = EmailChangeForm()
    if form.validate_on_submit():
        ok, err = update_email(current_user, form.email.data, form.current_password.data)
        if ok:
            log_action("user.update_email", entity_type="user", entity_id=current_user.id)
            return _render_tab(
                "email", flash_msg=_("Email updated."), flash_kind="success", **_email_ctx()
            )
        return _render_tab("email", form=form, flash_msg=_(err), flash_kind="danger")
    return _render_tab(
        "email", form=form, flash_msg=_("Please correct the errors below."), flash_kind="danger"
    )


@settings_bp.route("/profile/password", methods=["POST"])
@login_required
def submit_password():
    from app.core.sessions.service import delete_all_sessions, get_current_key

    form = PasswordChangeForm()
    if form.validate_on_submit():
        ok, err = change_password(current_user, form.current_password.data, form.new_password.data)
        if ok:
            # Someone changing their password may be doing it because another
            # device is signed in; only this one stays.
            delete_all_sessions(current_user, except_key=get_current_key())
            log_action("user.change_password", entity_type="user", entity_id=current_user.id)
            return _render_tab(
                "password",
                form=PasswordChangeForm(),
                flash_msg=_("Password changed."),
                flash_kind="success",
            )
        return _render_tab("password", form=form, flash_msg=_(err), flash_kind="danger")
    return _render_tab(
        "password", form=form, flash_msg=_("Please correct the errors below."), flash_kind="danger"
    )


@settings_bp.route("/profile/prefs", methods=["POST"])
@login_required
def submit_prefs():
    form = PreferencesForm()
    if form.validate_on_submit():
        update_preferences(
            current_user,
            form.locale.data,
            form.timezone.data,
            form.digest.data,
        )
        log_action(
            "user.update_prefs",
            entity_type="user",
            entity_id=current_user.id,
            changes={
                "locale": form.locale.data,
                "timezone": form.timezone.data,
                "digest": form.digest.data,
            },
        )
        return _render_tab(
            "prefs", flash_msg=_("Preferences updated."), flash_kind="success", **_prefs_ctx()
        )
    return _render_tab(
        "prefs", form=form, flash_msg=_("Please correct the errors below."), flash_kind="danger"
    )


@settings_bp.route("/profile/security/setup", methods=["POST"])
@login_required
def security_setup_begin():
    """Generate a fresh secret and stash it in the session. Idempotent —
    repeated clicks re-generate (user might have lost the QR mid-setup)."""
    if current_user.is_totp_enabled:
        return _render_tab(
            "security",
            flash_msg=_("2FA is already enabled."),
            flash_kind="warning",
            **_security_ctx(),
        )
    session[_SECURITY_PENDING_SECRET] = generate_secret()
    return _render_tab("security", **_security_ctx())


@settings_bp.route("/profile/security/setup/cancel", methods=["POST"])
@login_required
def security_setup_cancel():
    session.pop(_SECURITY_PENDING_SECRET, None)
    return _render_tab("security", **_security_ctx())


@settings_bp.route("/profile/security/enable", methods=["POST"])
@login_required
def security_enable():
    """Confirm setup: user enters a code from their authenticator app, we
    verify against the pending secret, and only then persist it + emit
    recovery codes."""
    if current_user.is_totp_enabled:
        return _render_tab(
            "security",
            flash_msg=_("2FA is already enabled."),
            flash_kind="warning",
            **_security_ctx(),
        )

    pending = session.get(_SECURITY_PENDING_SECRET)
    if not pending:
        return _render_tab(
            "security",
            flash_msg=_("Setup expired — start again."),
            flash_kind="danger",
            **_security_ctx(),
        )

    form = EnableTotpForm()
    if not form.validate_on_submit() or not verify_totp(pending, form.code.data):
        return _render_tab(
            "security",
            flash_msg=_("Code is invalid. Try again."),
            flash_kind="danger",
            **_security_ctx(),
        )

    codes = enable_totp(current_user, pending)
    session.pop(_SECURITY_PENDING_SECRET, None)
    session[_SECURITY_FRESH_CODES] = codes  # shown once on the next render
    log_action("user.totp_enabled", entity_type="user", entity_id=current_user.id)
    return _render_tab(
        "security",
        flash_msg=_("2FA enabled. Save your recovery codes — they will not be shown again."),
        flash_kind="success",
        **_security_ctx(),
    )


def _second_factor_error() -> str | None:
    """Check the posted code (TOTP or recovery). None when it is good."""
    form = TotpCodeForm()
    if not form.validate_on_submit():
        return _("Code required.")
    code = (form.code.data or "").strip()
    if verify_totp(current_user.totp_secret, code) or consume_recovery_code(current_user, code):
        return None
    log_action("user.totp_failed", entity_type="user", entity_id=current_user.id)
    return _("Code is invalid.")


@settings_bp.route("/profile/security/disable", methods=["POST"])
@limiter.limit("10 per minute")
@login_required
def security_disable():
    """Disable 2FA — requires a current TOTP code (or recovery code) as
    proof-of-possession. Keeps an attacker with only a stolen session from
    turning 2FA off."""
    if not current_user.is_totp_enabled:
        return _render_tab("security", **_security_ctx())

    error = _second_factor_error()
    if error:
        return _render_tab("security", flash_msg=error, flash_kind="danger", **_security_ctx())

    disable_totp(current_user)
    log_action("user.totp_disabled", entity_type="user", entity_id=current_user.id)
    return _render_tab(
        "security", flash_msg=_("2FA disabled."), flash_kind="success", **_security_ctx()
    )


@settings_bp.route("/profile/security/recovery/regenerate", methods=["POST"])
@limiter.limit("10 per minute")
@login_required
def security_recovery_regen():
    """Mint fresh recovery codes. Old ones become useless immediately.

    Asks for a code like `security_disable` does. A recovery code is accepted
    there, so minting them freely would let a stolen session turn 2FA off in
    two steps.
    """
    if not current_user.is_totp_enabled:
        return _render_tab("security", **_security_ctx())
    error = _second_factor_error()
    if error:
        return _render_tab("security", flash_msg=error, flash_kind="danger", **_security_ctx())
    codes = regenerate_recovery_codes(current_user)
    session[_SECURITY_FRESH_CODES] = codes
    log_action("user.totp_recovery_regen", entity_type="user", entity_id=current_user.id)
    return _render_tab(
        "security",
        flash_msg=_("New recovery codes generated. Old ones no longer work."),
        flash_kind="success",
        **_security_ctx(),
    )


@settings_bp.route("/profile/oauth/<provider>/unlink", methods=["POST"])
@login_required
def oauth_unlink(provider: str):
    from app.core.models.oauth_account import OAuthAccount

    account = OAuthAccount.query.filter_by(user_id=current_user.id, provider=provider).first()
    if not account:
        return _render_tab(
            "oauth", flash_msg=_("Account not found."), flash_kind="danger", **_oauth_ctx()
        )

    # Kilitlenme koruması: şifre de yok ve başka OAuth da yok → çıkaramaz
    other_oauth = OAuthAccount.query.filter(
        OAuthAccount.user_id == current_user.id,
        OAuthAccount.provider != provider,
    ).count()
    if not current_user.password_hash and other_oauth == 0:
        return _render_tab(
            "oauth",
            flash_msg=_("Cannot unlink — this is your only login method. Set a password first."),
            flash_kind="danger",
            **_oauth_ctx(),
        )

    db.session.delete(account)
    db.session.commit()
    log_action("user.oauth_unlinked", entity_type="oauth_account", changes={"provider": provider})
    return _render_tab(
        "oauth",
        flash_msg=_("%(provider)s account unlinked.", provider=provider.capitalize()),
        flash_kind="success",
        **_oauth_ctx(),
    )


@settings_bp.route("/profile/sessions/<session_key>/revoke", methods=["POST"])
@login_required
def revoke_session(session_key: str):
    from app.core.sessions.service import UserSession, delete_session

    record = UserSession.query.filter_by(session_key=session_key, user_id=current_user.id).first()
    if record:
        delete_session(session_key)
        log_action("user.session_revoked", entity_type="user_session", entity_id=str(record.id))
    return _render_tab(
        "sessions", flash_msg=_("Device signed out."), flash_kind="success", **_sessions_ctx()
    )


@settings_bp.route("/profile/sessions/revoke-all", methods=["POST"])
@login_required
def revoke_all_sessions():
    from app.core.sessions.service import delete_all_sessions, get_current_key

    current_key = get_current_key()
    count = delete_all_sessions(current_user, except_key=current_key)
    log_action(
        "user.sessions_revoked_all",
        entity_type="user",
        entity_id=current_user.id,
        changes={"count": count},
    )
    return _render_tab(
        "sessions",
        flash_msg=_("%(n)d other device(s) signed out.", n=count),
        flash_kind="success",
        **_sessions_ctx(),
    )


@settings_bp.route("/system", methods=["GET", "POST"])
@login_required
def system():
    if not current_user.is_superuser:
        from app.core.rbac.service import user_has_permission

        if not user_has_permission(current_user, "system.manage"):
            abort(403)

    from app.core.settings.service import get_system_setting, set_system_setting
    from app.core.settings.system_forms import build_system_settings_form
    from app.core.settings.toggle_registry import all_system_toggles, toggle_credentials_ok

    toggles = all_system_toggles()
    form = build_system_settings_form()
    if request.method == "GET":
        form.app_name.data = get_system_setting("app_name", "ScrapeMind")
        form.default_locale.data = get_system_setting("default_locale", "tr")
        form.oauth_auto_register.data = bool(get_system_setting("oauth_auto_register", False))
        form.registration_open.data = bool(get_system_setting("registration_open", True))
        form.max_user_channels.data = get_system_setting(
            "max_user_channels", current_app.config.get("MAX_USER_CHANNELS", 10)
        )
        for toggle in toggles:
            # A module-registered toggle usually gates something metered or
            # licensed, so "never configured" means off unless the toggle
            # declares otherwise (see toggle_registry's docstring).
            form[toggle.key].data = bool(get_system_setting(toggle.key, toggle.default))

    if form.validate_on_submit():
        set_system_setting("app_name", form.app_name.data.strip(), updated_by_id=current_user.id)
        set_system_setting(
            "default_locale", form.default_locale.data, updated_by_id=current_user.id
        )
        set_system_setting(
            "oauth_auto_register", form.oauth_auto_register.data, updated_by_id=current_user.id
        )
        set_system_setting(
            "registration_open", form.registration_open.data, updated_by_id=current_user.id
        )
        set_system_setting(
            "max_user_channels", int(form.max_user_channels.data), updated_by_id=current_user.id
        )
        for toggle in toggles:
            set_system_setting(
                toggle.key, bool(form[toggle.key].data), updated_by_id=current_user.id
            )
        log_action("system_settings.update", entity_type="system_settings", entity_id=None)
        flash(_("System settings saved."), "success")
        return redirect(url_for("settings.system"))

    return render_template(
        "settings/system.html",
        form=form,
        system_toggles=[(t, toggle_credentials_ok(t)) for t in toggles],
    )


@settings_bp.route("/set-locale/<lang>", methods=["GET"])
def set_locale(lang: str):
    from flask import make_response

    from app.core.i18n.utils import SUPPORTED_LOCALES

    if lang not in SUPPORTED_LOCALES:
        abort(400)

    if current_user.is_authenticated:
        # `users.locale`, the column the locale selector, the profile form,
        # digest emails and the API read. This used to write
        # `UserSettings.settings["locale"]`, which nothing reads, so the choice
        # lasted only as long as the cookie below (tests/core/test_set_locale.py).
        current_user.locale = lang
        db.session.commit()

    referrer = request.referrer or url_for("dashboard.index")
    response = make_response(redirect(referrer))
    response.set_cookie("lang", lang, max_age=30 * 24 * 60 * 60, path="/")
    return response
