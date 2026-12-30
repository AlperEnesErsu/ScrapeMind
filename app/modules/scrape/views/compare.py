"""Researcher comparison page: "you" next to the authors you follow.

The page itself renders without touching OpenAlex; the table is a separate
HTMX fragment (`researcher_compare_table`), the same split the dashboard's
researcher card uses, so a slow OpenAlex delays the table, never the page.
Both routes 404 while the admin switch (`researcher_compare_enabled`) is off,
and for a `?group=` that is not the current user's.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from flask import abort, current_app, render_template, request
from flask_login import current_user, login_required

from app.modules.scrape.routes import scrape_bp


def _guard_and_group():
    """404 unless the feature is on; the requested group, which must be the
    current user's own, or None for "all followed authors"."""
    from app.modules.scrape.models import AuthorGroup
    from app.modules.scrape.service import compare_enabled

    if not compare_enabled():
        abort(404)
    group_id = request.args.get("group", type=int)
    if group_id is None:
        return None
    group = AuthorGroup.query.filter_by(id=group_id, user_id=current_user.id).first()
    if group is None:
        abort(404)
    return group


def _sort_arg() -> str:
    from app.modules.scrape.service.compare import DEFAULT_SORT, SORT_KEYS

    sort = request.args.get("sort", DEFAULT_SORT)
    return sort if sort in SORT_KEYS else DEFAULT_SORT


@scrape_bp.route("/profile/compare", methods=["GET"])
@login_required
def researcher_compare():
    from app.modules.scrape.service import list_author_groups

    group = _guard_and_group()
    return render_template(
        "scrape/compare.html",
        groups=list_author_groups(current_user),
        group=group,
        sort=_sort_arg(),
    )


@scrape_bp.route("/profile/compare/table", methods=["GET"])
@login_required
def researcher_compare_table():
    from app.modules.scrape.service import build_comparison

    group = _guard_and_group()
    tz = ZoneInfo(current_app.config.get("BABEL_DEFAULT_TIMEZONE", "Europe/Istanbul"))
    comparison = build_comparison(
        current_user, group=group, sort=_sort_arg(), today=datetime.now(tz).date()
    )
    return render_template("scrape/_compare_table.html", c=comparison, group=group)
