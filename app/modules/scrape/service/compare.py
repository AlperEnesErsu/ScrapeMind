"""Researcher comparison: "you" next to the authors you follow.

Spec: `docs/superpowers/specs/2026-12-20-researcher-compare-design.md`.

The person looking is the researcher themself; the peers are their own
choice (followed authors, optionally narrowed to one author group), so the
comparison is fair by field and needs no one's consent — OpenAlex metrics
are public.

Two rules carry the design:

- "You" comes only from `academic.service.verified_orcid(user)` — an
  unverified ORCID may belong to anyone and never enters a comparison.
- Every row is measured at the same moment (`author_metrics.metrics_for`,
  one batched call behind a shared cache). The `UserAuthor.works_count` /
  `cited_by_count` snapshots are written only when a follow is resolved and
  are deliberately not read here: fresh "you" against a year-old peer is
  not a comparison.

This module never writes to the database.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

SORT_KEYS = (
    "works_count",
    "cited_by_count",
    "h_index",
    "i10_index",
    "cited_this_year",
    "cited_last_year",
)
DEFAULT_SORT = "cited_by_count"
SETTING_KEY = "researcher_compare_enabled"


def compare_enabled() -> bool:
    """The admin switch, read on every call. Anything but a real bool (a hand
    edited JSON value) counts as the default, which is on."""
    from app.core.settings.service import get_system_setting

    value = get_system_setting(SETTING_KEY, True)
    return value if isinstance(value, bool) else True


@dataclass
class Row:
    name: str
    openalex_id: str
    is_self: bool
    not_found: bool = False
    works_count: int | None = None
    cited_by_count: int | None = None
    h_index: int | None = None
    i10_index: int | None = None
    cited_this_year: int | None = None
    cited_last_year: int | None = None


@dataclass
class Comparison:
    status: str  # "ok" | "no_orcid" | "unresolved" | "lookup_failed" | "openalex_disabled"
    rows: list[Row] = field(default_factory=list)
    rank: int | None = None
    ranked: int = 0
    sort: str = DEFAULT_SORT
    year: int = 0
    failed: bool = False
    unresolved_follows: int = 0


def _peers(user, group) -> list:
    """The user's followed authors — active and paused alike (grouping an
    author pauses the follow, Faz 6, and must not drop them from here)."""
    from app.modules.scrape.models import AuthorGroupMember, UserAuthor

    query = UserAuthor.query.filter(UserAuthor.user_id == user.id)
    if group is not None:
        query = query.join(AuthorGroupMember, AuthorGroupMember.user_author_id == UserAuthor.id)
        query = query.filter(AuthorGroupMember.group_id == group.id)
    return query.order_by(UserAuthor.author_name).all()


def _fill(row: Row, metrics: dict | None, year: int) -> None:
    if metrics is None:
        return
    by_year = metrics.get("by_year") or {}
    row.works_count = metrics.get("works_count")
    row.cited_by_count = metrics.get("cited_by_count")
    row.h_index = metrics.get("h_index")
    row.i10_index = metrics.get("i10_index")
    row.cited_this_year = by_year.get(str(year), 0)
    row.cited_last_year = by_year.get(str(year - 1), 0)


def build_comparison(user, *, group, sort: str, today: date) -> Comparison:
    """Rows for "you" and the followed authors (or one group's members),
    sorted by `sort` descending, ties by name, missing values last.

    `today` is passed in so the year columns are the caller's calendar year
    (the view uses `BABEL_DEFAULT_TIMEZONE`); OpenAlex counts citations per
    calendar year, so "this year" is not a rolling 12 months.
    """
    from app.modules.academic.service import verified_orcid
    from app.modules.scrape.service import author_metrics, researcher

    sort = sort if sort in SORT_KEYS else DEFAULT_SORT
    result = Comparison(status="ok", sort=sort, year=today.year)

    ident = verified_orcid(user)
    if ident is None:
        result.status = "no_orcid"
        return result
    if not researcher._openalex_enabled():
        result.status = "openalex_disabled"
        return result
    self_id, failed = researcher.lookup_author(ident)
    if not self_id:
        result.status = "lookup_failed" if failed else "unresolved"
        return result

    rows = [Row(name="", openalex_id=self_id, is_self=True)]
    seen = {self_id}
    for peer in _peers(user, group):
        # Following your own ORCID is "you", whichever OpenAlex id (or none)
        # that follow resolved to — ids can diverge after an author merge.
        if peer.orcid and peer.orcid == ident.value:
            continue
        if not peer.openalex_id:
            result.unresolved_follows += 1
            continue
        if peer.openalex_id in seen:
            continue
        seen.add(peer.openalex_id)
        rows.append(Row(name=peer.author_name, openalex_id=peer.openalex_id, is_self=False))

    batch = author_metrics.metrics_for([r.openalex_id for r in rows])
    result.failed = batch.failed
    for row in rows:
        row.not_found = row.openalex_id in batch.not_found
        metrics = batch.found.get(row.openalex_id)
        _fill(row, metrics, today.year)
        if row.is_self and metrics and metrics.get("name"):
            row.name = metrics["name"]

    with_value = [r for r in rows if getattr(r, sort) is not None]
    without = [r for r in rows if getattr(r, sort) is None]
    with_value.sort(key=lambda r: (-getattr(r, sort), r.name.casefold()))
    without.sort(key=lambda r: r.name.casefold())
    result.rows = with_value + without
    result.ranked = len(with_value)
    for row in with_value:
        if row.is_self:
            # Level rows share a rank; the name order between them means nothing.
            result.rank = 1 + sum(getattr(r, sort) > getattr(row, sort) for r in with_value)
            break
    return result
