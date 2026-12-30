from flask import render_template
from flask_babel import gettext as _
from flask_login import current_user, login_required

from app.core.auth.decorators import permission_required
from app.modules.dashboard import dashboard_bp


@dashboard_bp.route("/")
@login_required
def index():
    """Kişisel 'Senin için' sayfası — her kullanıcı görür.
    Admin kullanıcıları doğrudan admin overview sayfasına yönlendirilir.
    """
    if current_user.is_superuser:
        from flask import redirect, url_for

        return redirect(url_for("dashboard.admin_overview"))

    from app.modules.academic.service import (
        list_user_identifiers,
        list_user_keywords,
        verified_orcid,
    )
    from app.modules.scrape.service import list_user_papers

    for_you = list_user_papers(current_user, limit=10)
    user_keywords = list_user_keywords(current_user)

    # Profile summary strip
    identifiers = list_user_identifiers(current_user)
    user_stats, steps = _user_stats_and_onboarding(user_keywords)

    return render_template(
        "dashboard/for_you.html",
        for_you=for_you,
        highlighted_media=_highlighted_media(for_you),
        has_interests=bool(user_keywords),
        user_keywords=user_keywords,
        user_keyword_values={kw.value for kw in user_keywords},
        user_stats=user_stats,
        **steps,
        weekly_insights=_weekly_insights(),
        top_keywords=_trending_keywords(),
        identifiers=identifiers,
        verified_identifier_count=sum(1 for i in identifiers if i.is_verified),
        # Only whether to ask for the card; building it may wait on OpenAlex,
        # so it is fetched after the page renders (researcher_card below).
        has_researcher_card=verified_orcid(current_user) is not None,
        latest_digest=_latest_digest(),
        # Real scan history + the next scheduled run for this user. Replaces the
        # old max(UserPaper.created_at) proxy, which reported "last update" as the
        # last time a paper happened to be linked — stale after any scan that
        # legitimately found nothing new.
        **_scan_context(),
        # Source selection — interest-aware suggested/other grouping (Faz 3).
        **_sources_context(),
    )


def _highlighted_media(for_you):
    """Videos/news from the user's own YouTube channels and RSS feeds get
    buried by the daily-volume academic sources in `for_you` (it orders by
    published_at across every kind). Surface them in their own section instead
    of competing for the same top-5 slots. Excludes ids already in
    `for_you[:5]` so a video that does make the top five isn't rendered twice."""
    from app.modules.scrape.service import list_user_papers

    top_ids = {r.id for r in for_you[:5]}
    return [
        r
        for r in list_user_papers(current_user, limit=5 + len(top_ids), kinds=("video", "news"))
        if r.id not in top_ids
    ][:5]


def _trending_keywords():
    """The most followed research interests across all users (recommendations)."""
    from sqlalchemy import func

    from app.extensions import db
    from app.modules.academic.models import Keyword, UserKeyword

    return (
        db.session.query(Keyword.value, func.count(UserKeyword.user_id).label("count"))
        .join(UserKeyword, Keyword.id == UserKeyword.keyword_id)
        .group_by(Keyword.value)
        .order_by(func.count(UserKeyword.user_id).desc())
        .limit(5)
        .all()
    )


def _user_stats_and_onboarding(user_keywords):
    """Library counters and the three onboarding steps derived from them."""
    from app.modules.scrape.service import count_all_notes, count_user_papers

    user_stats = {
        "interests_count": len(user_keywords),
        "favorites_count": count_user_papers(current_user, view="favorites"),
        "read_later_count": count_user_papers(current_user, view="read_later"),
        "notes_count": count_all_notes(current_user),
    }
    step1_done = len(user_keywords) > 0
    step2_done = count_user_papers(current_user, view="all") > 0
    step3_done = user_stats["favorites_count"] > 0 or user_stats["notes_count"] > 0
    steps = {
        "step1_done": step1_done,
        "step2_done": step2_done,
        "step3_done": step3_done,
        "onboarding_complete": step1_done and step2_done and step3_done,
    }
    return user_stats, steps


def _weekly_insights():
    """Last 7 days: newly linked papers, notes written, the most active interest."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import func

    from app.extensions import db
    from app.modules.scrape.models import PaperNote, UserPaper

    seven_days_ago = datetime.now(UTC) - timedelta(days=7)
    recent_papers_count = UserPaper.query.filter(
        UserPaper.user_id == current_user.id, UserPaper.created_at >= seven_days_ago
    ).count()
    recent_notes_count = (
        PaperNote.query.join(UserPaper)
        .filter(UserPaper.user_id == current_user.id, PaperNote.created_at >= seven_days_ago)
        .count()
    )
    top_keyword_row = (
        db.session.query(UserPaper.matched_keyword, func.count(UserPaper.id).label("count"))
        .filter(
            UserPaper.user_id == current_user.id,
            UserPaper.created_at >= seven_days_ago,
            UserPaper.matched_keyword.isnot(None),
        )
        .group_by(UserPaper.matched_keyword)
        .order_by(func.count(UserPaper.id).desc())
        .first()
    )
    return {
        "recent_papers_count": recent_papers_count,
        "recent_notes_count": recent_notes_count,
        "active_interest": top_keyword_row[0] if top_keyword_row else None,
    }


def _latest_digest():
    from app.modules.scrape.models import UserDigest

    return (
        UserDigest.query.filter_by(user_id=current_user.id)
        .order_by(UserDigest.created_at.desc())
        .first()
    )


def _render_interests_manager():
    """Re-render the interests manager card, and the counters that follow it.

    The card is not the only place the interest count appears -- the header
    pill and the stat strip show it too. Swapping the card alone left those two
    saying 0 while the card said 1, three counters disagreeing on one screen
    until the user happened to reload. The out-of-band fragment rides along on
    the same response.
    """
    from app.modules.academic.service import list_user_keywords

    user_keywords = list_user_keywords(current_user)
    return render_template(
        "dashboard/_interests_manager.html",
        user_keywords=user_keywords,
    ) + render_template(
        "dashboard/_interest_counts.html",
        interests_count=len(user_keywords),
    )


def _sources_context() -> dict:
    """Dashboard-side wrapper around the shared source-picker context (Faz 3
    Bölüm C) — used by the dashboard index and its HTMX partial re-render.
    The actual grouping logic lives in `scrape.service.sources_card_context`
    (scrape owns sources; dashboard just renders the card)."""
    from app.modules.scrape.service import sources_card_context

    return sources_card_context(current_user)


def _scan_context() -> dict:
    """Last/next scan + estimated duration for the current user. Same wrapper
    pattern as `_sources_context` — scrape owns the data, dashboard renders."""
    from app.modules.scrape.service import scan_status_context

    return scan_status_context(current_user)


def _render_sources_card():
    """Re-render the sources selection card (HTMX partial swaps), and the
    "n active sources" line beside it, which would otherwise keep the old number."""
    ctx = {**_scan_context(), **_sources_context()}
    return render_template("dashboard/_sources_card.html", **ctx) + render_template(
        "dashboard/_active_source_count.html", oob=True, **ctx
    )


@dashboard_bp.route("/researcher-card")
@login_required
def researcher_card():
    """The verified researcher's profile card, as an HTMX fragment."""
    from app.modules.scrape.service import compare_enabled, researcher_profile

    return render_template(
        "dashboard/_researcher_card.html",
        researcher=researcher_profile(current_user),
        compare_link=compare_enabled(),
    )


@dashboard_bp.route("/interests/add", methods=["POST"])
@login_required
def add_interest():
    from flask import flash, redirect, request, url_for
    from flask_babel import gettext as _

    from app.core.audit.middleware import log_action
    from app.modules.academic.service import add_user_keyword

    value = request.form.get("value", "").strip()
    if value:
        kw, err = add_user_keyword(current_user, value)
        if kw:
            log_action(
                "user.keyword_added",
                entity_type="keyword",
                entity_id=str(kw.id),
                changes={"value": kw.value},
            )
            flash(_("Interest added successfully."), "success")
        else:
            flash(_(err or "Failed to add interest."), "danger")
    else:
        flash(_("Interest name cannot be empty."), "danger")
    if request.headers.get("HX-Request"):
        return _render_interests_manager()
    return redirect(url_for("dashboard.index"))


@dashboard_bp.route("/interests/<int:keyword_id>/delete", methods=["POST"])
@login_required
def delete_interest(keyword_id: int):
    from flask import flash, redirect, request, url_for
    from flask_babel import gettext as _

    from app.core.audit.middleware import log_action
    from app.modules.academic.service import remove_user_keyword

    ok, err = remove_user_keyword(current_user, keyword_id)
    if ok:
        log_action("user.keyword_removed", entity_type="keyword", entity_id=str(keyword_id))
        flash(_("Interest removed successfully."), "success")
    else:
        flash(_(err or "Failed to remove interest."), "danger")
    if request.headers.get("HX-Request"):
        return _render_interests_manager()
    return redirect(url_for("dashboard.index"))


@dashboard_bp.route("/sources/toggle", methods=["POST"])
@login_required
def toggle_source():
    """Enable/disable one scrape source for the current user (opt-out model).
    Returns the re-rendered sources card for HTMX swaps."""
    from flask import abort, redirect, request, url_for

    from app.core.audit.middleware import log_action
    from app.modules.scrape.service import set_user_source
    from app.modules.scrape.sources import enabled_sources

    source_name = (request.form.get("source_name") or "").strip()
    if source_name not in enabled_sources():
        abort(400)
    enabled = request.form.get("enabled", "").lower() in ("true", "on", "1", "yes")
    set_user_source(current_user, source_name, enabled)
    log_action(
        "scrape.source_toggled",
        entity_type="source",
        entity_id=source_name,
        changes={"enabled": enabled},
    )
    if request.headers.get("HX-Request"):
        return _render_sources_card()
    return redirect(url_for("dashboard.index"))


@dashboard_bp.route("/digest/run", methods=["POST"])
@login_required
def run_digest_now():
    """Dev/manual trigger for the LLM digest — lets a user (or a developer
    testing the feature) get a briefing without waiting for Beat's nightly
    04:00 UTC run. Still requires a Celery worker to actually process it."""
    from flask import flash, redirect, request, url_for
    from flask_babel import gettext as _

    from app.core.audit.middleware import log_action
    from app.tasks.digest_tasks import run_for_user

    period = request.form.get("period", "daily")
    if period not in ("daily", "weekly"):
        period = "daily"

    async_result = run_for_user.delay(current_user.id, period)
    log_action(
        "digest.manual_run",
        entity_type="user",
        entity_id=str(current_user.id),
        changes={"period": period, "task_id": getattr(async_result, "id", None)},
    )
    if request.headers.get("HX-Request"):
        return "", 202
    flash(_("Your briefing is being generated — it'll show up here shortly."), "info")
    return redirect(url_for("dashboard.index"))


ACTION_LABELS = {
    "auth.login": "Giriş Yapıldı",
    "auth.logout": "Çıkış Yapıldı",
    "auth.register": "Yeni Kayıt",
    "paper.favorite_toggled": "Favori Durumu Değiştirildi",
    "paper.dismissed": "Makale Gizlendi",
    "paper.undismissed": "Makale Gizlemesi Geri Alındı",
    "paper.note_added": "Not Eklendi",
    "paper.note_deleted": "Not Silindi",
    "paper.note_edited": "Not Düzenlendi",
    "paper.analysis_generated": "AI Analiz Üretildi",
    "paper.translation_generated": "Türkçe Çeviri Üretildi",
    "paper.chat_message_sent": "Yapay Zekaya Soru Soruldu",
    "scrape.manual_run": "Taramayı Tetikledi",
    "scrape.source_toggled": "Kaynak Tercihi Değiştirildi",
    "user.keyword_added": "İlgi Alanı Eklendi",
    "user.keyword_removed": "İlgi Alanı Kaldırıldı",
    "digest.manual_run": "Brifing Tetiklendi",
    "user.llm_key_updated": "AI Anahtarı Güncellendi",
    "user.llm_key_cleared": "AI Anahtarı Kaldırıldı",
    "user.feed_added": "RSS Kaynağı Eklendi",
    "user.feed_removed": "RSS Kaynağı Kaldırıldı",
    "user.feed_toggled": "RSS Kaynağı Aç/Kapat",
    "user.channel_added": "YouTube Kanalı Eklendi",
    "user.channel_removed": "YouTube Kanalı Kaldırıldı",
    "user.channel_toggled": "YouTube Kanalı Aç/Kapat",
}


def _source_quota_rows() -> list[dict]:
    """This week's consumption for every source that actually has a weekly
    budget (Faz 5.1).

    Sources with no configured quota — which is all of them until the patent
    and Scopus adapters land — are omitted rather than listed as "0 / 0": a
    panel of meaningless zeroes trains admins to ignore the panel.

    Never raises; the admin overview must render even when the quota table is
    unreachable.
    """
    from datetime import timedelta

    try:
        from app.modules.scrape.ratelimit import quota_byte_limit, quota_limit, quota_usage
        from app.modules.scrape.sources import SOURCE_META

        rows = []
        for name in sorted(SOURCE_META):
            if quota_limit(name) <= 0 and quota_byte_limit(name) <= 0:
                continue
            usage = quota_usage(name)
            usage["label"] = SOURCE_META[name].get("label", name)
            # The panel says when the budget frees up, which is the *end* of
            # the current window, not its start.
            usage["resets_at"] = usage["window_start"] + timedelta(days=7)
            rows.append(usage)
        return rows
    except Exception:  # noqa: BLE001 — a status panel must not break a render
        return []


def _health_status() -> dict[str, str]:
    """Broker, worker and scheduler health for the admin overview panel.

    Delegates to `app.core.health.system_health`, which reads two Redis keys.
    This used to run `celery inspect ping` instead -- a broadcast RPC that
    blocks for its whole timeout when nothing answers, so the admin overview
    took twelve seconds to render exactly when an admin had opened it to find
    out what was broken. `app/core/health.py` had already written that hazard
    down and avoided it; this panel walked into it anyway.

    Sharing the source also means the two panels agree. They did not: this one
    said "Celery: active (1 worker)" off an inspect ping while the sidebar said
    "Worker: down" off the heartbeat key, on the same screen.
    """
    from app.core.health import system_health

    health = system_health()
    return {
        "db": health["database"],
        "redis": health["redis"],
        "worker": health["worker"],
        "beat": health["beat"],
    }


@dashboard_bp.route("/admin/overview")
@login_required
@permission_required("dashboard.admin")
def admin_overview():
    """Admin dashboard — sistem metrikleri ve son aktivite."""
    from datetime import UTC, datetime, timedelta

    from app.core.models.audit import AuditLog
    from app.core.models.menu import MenuItem
    from app.core.models.permission import Permission
    from app.core.models.role import Role
    from app.core.models.user import User

    metrics = {
        "users_total": User.query.filter(User.deleted_at.is_(None)).count(),
        "users_active": User.query.filter(
            User.deleted_at.is_(None), User.is_active.is_(True)
        ).count(),
        "users_locked": User.query.filter(
            User.deleted_at.is_(None), User.is_locked.is_(True)
        ).count(),
        "roles_total": Role.query.filter(Role.deleted_at.is_(None)).count(),
        "permissions_total": Permission.query.count(),
        "menu_items_total": MenuItem.query.count(),
    }
    recent_logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(10).all()
    last_login_user = (
        User.query.filter(User.deleted_at.is_(None), User.last_login_at.isnot(None))
        .order_by(User.last_login_at.desc())
        .first()
    )

    from sqlalchemy import func

    from app.extensions import db
    from app.modules.academic.models import Keyword, UserKeyword

    top_keywords = (
        db.session.query(Keyword.value, func.count(UserKeyword.user_id).label("count"))
        .join(UserKeyword, Keyword.id == UserKeyword.keyword_id)
        .group_by(Keyword.value)
        .order_by(func.count(UserKeyword.user_id).desc())
        .limit(5)
        .all()
    )

    # Calculate Trend indicators (A4)
    now = datetime.now(UTC)
    seven_days_ago = now - timedelta(days=7)
    fourteen_days_ago = now - timedelta(days=14)

    new_users_last_7 = User.query.filter(
        User.created_at >= seven_days_ago, User.deleted_at.is_(None)
    ).count()
    new_users_prev_7 = User.query.filter(
        User.created_at >= fourteen_days_ago,
        User.created_at < seven_days_ago,
        User.deleted_at.is_(None),
    ).count()
    user_trend = new_users_last_7 - new_users_prev_7

    logs_last_7 = AuditLog.query.filter(AuditLog.created_at >= seven_days_ago).count()
    logs_prev_7 = AuditLog.query.filter(
        AuditLog.created_at >= fourteen_days_ago, AuditLog.created_at < seven_days_ago
    ).count()
    logs_trend = logs_last_7 - logs_prev_7

    health_status = _health_status()

    return render_template(
        "dashboard/admin_overview.html",
        source_quotas=_source_quota_rows(),
        metrics=metrics,
        recent_logs=recent_logs,
        last_login_user=last_login_user,
        top_keywords=top_keywords,
        new_users_last_7=new_users_last_7,
        user_trend=user_trend,
        logs_last_7=logs_last_7,
        logs_trend=logs_trend,
        health_status=health_status,
        action_labels=ACTION_LABELS,
    )


@dashboard_bp.route("/notifications")
@login_required
def list_notifications():
    """Retrieve notifications for the current user."""
    from app.core.models.notification import Notification
    from app.extensions import db

    notifications = (
        Notification.query.filter_by(user_id=current_user.id)
        .order_by(Notification.created_at.desc())
        .limit(10)
        .all()
    )

    for n in notifications:
        n.is_read = True
    db.session.commit()

    return render_template("core/_notifications_dropdown.html", notifications=notifications)


@dashboard_bp.route("/notifications/all")
@login_required
def all_notifications():
    """Full, paginated notification history — the dropdown only shows 10.

    Opening the page does NOT mark everything read (unlike the dropdown); the
    user marks read explicitly, so the unread badge survives a glance.
    """
    from flask import request

    from app.core.models.notification import Notification

    page = request.args.get("page", 1, type=int)
    notifications = (
        Notification.query.filter_by(user_id=current_user.id)
        .order_by(Notification.created_at.desc())
        .paginate(page=page, per_page=20, error_out=False)
    )
    unread = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
    return render_template(
        "core/notifications_all.html", notifications=notifications, unread=unread
    )


@dashboard_bp.route("/notifications/read-all", methods=["POST"])
@login_required
def mark_all_notifications_read():
    """Mark every notification for this user as read. Bulk UPDATE, no row load."""
    from flask import flash, redirect, url_for

    from app.core.models.notification import Notification
    from app.extensions import db

    updated = Notification.query.filter_by(user_id=current_user.id, is_read=False).update(
        {Notification.is_read: True}, synchronize_session=False
    )
    db.session.commit()
    flash(_("Marked %(n)s notifications as read.", n=updated), "success")
    return redirect(url_for("dashboard.all_notifications"))
