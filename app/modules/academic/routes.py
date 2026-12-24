"""Academic module routes.

verify-email buraya taşındı (core/auth/routes.py'den).
identifiers + interests profil tab rotaları buraya taşındı (core/settings/routes.py'den).

Kural: core, modülü import edemez — her iki yönlü bağımlılık da yasaktır.
Modül → core import: OK.  Core → modül import: YASAK.
"""

import hmac
import secrets

from flask import (
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_babel import _
from flask_login import current_user, login_required

from app.core.audit.middleware import log_action
from app.extensions import db, limiter
from app.modules.academic import academic_bp
from app.modules.academic.forms import AddIdentifierForm, AddKeywordForm
from app.modules.academic.models import IdentifierType, UserIdentifier
from app.modules.academic.orcid_oauth import (
    OrcidExchangeError,
    authorize_url,
    exchange_code,
    orcid_configured,
)
from app.modules.academic.service import (
    add_identifier,
    add_user_keywords_bulk,
    delete_identifier,
    list_user_identifiers,
    list_user_keywords,
    make_email_verify_token,
    remove_user_keyword,
    verify_email_token,
    verify_orcid,
)

# ------------------------------------------------------------------ #
# Profil tab context builders (modül tarafı)
# ------------------------------------------------------------------ #


def _identifiers_ctx():
    form = AddIdentifierForm()
    types = (
        IdentifierType.query.filter(IdentifierType.deleted_at.is_(None))
        .order_by(IdentifierType.name)
        .all()
    )
    form.type_code.choices = [(t.code, t.name) for t in types] or [("email", "Email")]
    return {
        "form": form,
        "identifiers": list_user_identifiers(current_user),
        "orcid_connect_enabled": orcid_configured(),
        # The author page belongs to scrape; link to it only when installed.
        "author_page_available": "scrape.live_author" in current_app.view_functions,
    }


def _interests_ctx():
    return {"form": AddKeywordForm(), "keywords": list_user_keywords(current_user)}


def _register_tabs():
    """Register the academic settings tabs at startup, and name the page they
    share with the scrape module's -- in ScrapeMind the product settings are
    research settings (issue #58). The menu entry is in manifest.py.
    """
    from app.core.settings.tab_registry import register_profile_tab, set_workspace_title

    set_workspace_title("Research Settings")
    register_profile_tab("identifiers", "bi-person-vcard", "Academic Identifiers", _identifiers_ctx)
    register_profile_tab("interests", "bi-tags", "Research Interests", _interests_ctx)


def _user_panel_ctx(user):
    return {"identifiers": list_user_identifiers(user), "keywords": list_user_keywords(user)}


def _register_user_panel():
    """Show the academic profile on the admin's user page. Read-only there:
    only the user edits it."""
    from app.core.users.panel_registry import register_user_panel

    register_user_panel("academic", "academic/_user_panel.html", _user_panel_ctx)


# ------------------------------------------------------------------ #
# Email doğrulama (core/auth'dan taşındı)
# ------------------------------------------------------------------ #


@academic_bp.route("/verify-email/<token>")
@limiter.limit("10 per minute")
def verify_email(token: str):
    ident = verify_email_token(token)
    if ident is None:
        flash(_("Verification link is invalid or expired."), "danger")
    else:
        log_action(
            "user.email_verified",
            entity_type="user_identifier",
            entity_id=str(ident.id),
            changes={"email": ident.value},
        )
        flash(_("Email verified."), "success")
    if current_user.is_authenticated:
        return redirect(url_for("settings.workspace", tab="identifiers"))
    return redirect(url_for("auth.login"))


# ------------------------------------------------------------------ #
# Profil tab POST rotaları (core/settings'ten taşındı)
# ------------------------------------------------------------------ #


def _render_tab(tab: str, **ctx):
    return render_template(f"settings/_tab_{tab}.html", active_tab=tab, **ctx)


@academic_bp.route("/profile/identifiers/add", methods=["POST"])
@login_required
def submit_identifier_add():
    form = AddIdentifierForm()
    types = IdentifierType.query.filter(IdentifierType.deleted_at.is_(None)).all()
    form.type_code.choices = [(t.code, t.name) for t in types]

    if form.validate_on_submit():
        ident, err = add_identifier(current_user, form.type_code.data, form.value.data)
        if err:
            return _render_tab(
                "identifiers", flash_msg=_(err), flash_kind="danger", **_identifiers_ctx()
            )
        log_action(
            "user.identifier_added",
            entity_type="user_identifier",
            entity_id=str(ident.id),
            changes={"type": form.type_code.data, "value": ident.value},
        )
        if form.type_code.data == "email":
            token = make_email_verify_token(ident)
            verify_url = url_for("academic.verify_email", token=token, _external=True)
            from flask import current_app

            from app.core.email.service import send_email_verification

            sent, dev_url = send_email_verification(current_user, ident.value, verify_url)
            if not sent and dev_url and current_app.debug:
                return _render_tab(
                    "identifiers",
                    flash_msg=_("Dev mode: verification link → %(url)s", url=dev_url),
                    flash_kind="info",
                    **_identifiers_ctx(),
                )
            return _render_tab(
                "identifiers",
                flash_msg=_("Identifier added — a verification link has been sent."),
                flash_kind="success",
                **_identifiers_ctx(),
            )
        return _render_tab(
            "identifiers",
            flash_msg=_("Identifier added."),
            flash_kind="success",
            **_identifiers_ctx(),
        )
    return _render_tab(
        "identifiers",
        flash_msg=_("Please correct the errors below."),
        flash_kind="danger",
        **_identifiers_ctx(),
    )


# ------------------------------------------------------------------ #
# ORCID ile bağla (OAuth) — sahipliği kanıtlar
# ------------------------------------------------------------------ #

ORCID_STATE_KEY = "orcid_oauth_state"


def _identifiers_tab():
    return redirect(url_for("settings.workspace", tab="identifiers"))


def _orcid_failed(reason: str, msgid: str):
    log_action("user.identifier_verify_failed", changes={"reason": reason, "method": "orcid_oauth"})
    flash(_(msgid), "danger")
    return _identifiers_tab()


@academic_bp.route("/profile/identifiers/orcid/connect")
@login_required
@limiter.limit("10 per minute")
def orcid_connect():
    if not orcid_configured():
        abort(404)
    state = secrets.token_urlsafe(32)
    session[ORCID_STATE_KEY] = state
    redirect_uri = url_for("academic.orcid_callback", _external=True)
    return redirect(authorize_url(state, redirect_uri))


@academic_bp.route("/profile/identifiers/orcid/callback")
@login_required
def orcid_callback():
    if not orcid_configured():
        abort(404)
    # Single use: whatever happens next, this state is spent.
    expected = session.pop(ORCID_STATE_KEY, None)
    given = request.args.get("state", "")
    if not expected:
        # Nothing in the session at all: it expired (or was cleared) while the
        # user was on orcid.org. Not a forgery -- tell them what happened.
        return _orcid_failed(
            "state_missing", "Your session ended during ORCID sign-in. Please try again."
        )
    if not hmac.compare_digest(expected, given):
        return _orcid_failed(
            "state_mismatch", "ORCID connection could not be verified. Please try again."
        )
    if request.args.get("error"):
        flash(_("ORCID connection was cancelled."), "info")
        return _identifiers_tab()
    code = request.args.get("code", "")
    if not code:
        return _orcid_failed(
            "missing_code", "ORCID connection could not be verified. Please try again."
        )

    redirect_uri = url_for("academic.orcid_callback", _external=True)
    try:
        info = exchange_code(code, redirect_uri)
    except OrcidExchangeError:
        return _orcid_failed(
            "exchange_failed", "ORCID could not be reached. Please try again later."
        )

    res = verify_orcid(current_user, info["orcid"])
    if res.error:
        return _orcid_failed("refused", res.error)

    for uid in res.evicted_user_ids:
        log_action(
            "user.identifier_evicted",
            entity_type="user",
            entity_id=str(uid),
            changes={"orcid": info["orcid"], "method": "orcid_oauth"},
        )
    if res.already_verified:
        flash(_("This ORCID is already verified on your account."), "info")
        return _identifiers_tab()

    log_action(
        "user.identifier_verified",
        entity_type="user_identifier",
        entity_id=str(res.identifier.id),
        changes={"orcid": info["orcid"], "method": "orcid_oauth"},
    )
    # Modules that build on a verified ORCID (scrape: OpenAlex profile) hook
    # in here; core/academic never imports them. A hook failure must not undo
    # or hide a verification that already succeeded.
    for hook in current_app.extensions.get("orcid_verified_hooks", []):
        try:
            hook(res.identifier)
        except Exception:  # noqa: BLE001
            current_app.logger.exception("orcid_verified_hook_failed")
    flash(_("ORCID verified."), "success")
    return _identifiers_tab()


@academic_bp.route("/profile/identifiers/<int:ident_id>/delete", methods=["POST"])
@login_required
def submit_identifier_delete(ident_id: int):
    ok, err = delete_identifier(current_user, ident_id)
    if not ok:
        return _render_tab(
            "identifiers", flash_msg=_(err), flash_kind="danger", **_identifiers_ctx()
        )
    log_action("user.identifier_deleted", entity_type="user_identifier", entity_id=str(ident_id))
    return _render_tab(
        "identifiers",
        flash_msg=_("Identifier removed."),
        flash_kind="success",
        **_identifiers_ctx(),
    )


@academic_bp.route("/profile/identifiers/<int:ident_id>/resend", methods=["POST"])
@login_required
def submit_identifier_resend(ident_id: int):
    ident = db.session.get(UserIdentifier, ident_id)
    if ident is None or ident.user_id != current_user.id or ident.is_verified:
        abort(404)
    if ident.type.code != "email":
        abort(404)
    token = make_email_verify_token(ident)
    verify_url = url_for("academic.verify_email", token=token, _external=True)
    log_action(
        "user.identifier_verify_resent", entity_type="user_identifier", entity_id=str(ident_id)
    )
    from flask import current_app

    if current_app.debug:
        return _render_tab(
            "identifiers",
            flash_msg=_("Dev mode: verification link → %(url)s", url=verify_url),
            flash_kind="info",
            **_identifiers_ctx(),
        )
    return _render_tab(
        "identifiers",
        flash_msg=_("Verification link re-sent."),
        flash_kind="success",
        **_identifiers_ctx(),
    )


@academic_bp.route("/profile/interests/add", methods=["POST"])
@login_required
def submit_keyword_add():
    form = AddKeywordForm()
    if form.validate_on_submit():
        added, skipped = add_user_keywords_bulk(current_user, form.value.data)

        for kw in added:
            log_action(
                "user.keyword_added",
                entity_type="keyword",
                entity_id=str(kw.id),
                changes={"value": kw.value},
            )

        if not added and not skipped:
            return _render_tab(
                "interests",
                flash_msg=_("No valid keywords found."),
                flash_kind="warning",
                **_interests_ctx(),
            )

        if not skipped:
            msg = (
                _("%(n)d keywords added.", n=len(added)) if len(added) > 1 else _("Keyword added.")
            )
            return _render_tab("interests", flash_msg=msg, flash_kind="success", **_interests_ctx())

        msg = _("%(n)d added, %(s)d already following.", n=len(added), s=len(skipped))
        return _render_tab("interests", flash_msg=msg, flash_kind="info", **_interests_ctx())

    return _render_tab(
        "interests",
        flash_msg=_("Please correct the errors below."),
        flash_kind="danger",
        **_interests_ctx(),
    )


@academic_bp.route("/profile/interests/<int:keyword_id>/delete", methods=["POST"])
@login_required
def submit_keyword_delete(keyword_id: int):
    ok, err = remove_user_keyword(current_user, keyword_id)
    if not ok:
        return _render_tab("interests", flash_msg=_(err), flash_kind="danger", **_interests_ctx())
    log_action("user.keyword_removed", entity_type="keyword", entity_id=str(keyword_id))
    return _render_tab(
        "interests", flash_msg=_("Keyword removed."), flash_kind="success", **_interests_ctx()
    )
