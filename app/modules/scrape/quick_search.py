"""What the topbar search box finds in this module: papers and topics."""

from __future__ import annotations

from sqlalchemy import or_

from app.core.models.user import User
from app.core.search.registry import register_search_section
from app.extensions import db
from app.modules.academic.models import Keyword
from app.modules.scrape.models import Paper, UserPaper

_LIMIT = 5


def search_papers(user: User, q: str) -> list[UserPaper]:
    """Papers matching title, abstract, matched keyword or authors — scoped to
    the user's own feed, never another user's library."""
    like = f"%{q}%"
    return (
        UserPaper.query.join(Paper)
        .filter(
            UserPaper.user_id == user.id,
            UserPaper.dismissed_at.is_(None),
            or_(
                Paper.title.ilike(like),
                Paper.abstract.ilike(like),
                UserPaper.matched_keyword.ilike(like),
                db.func.lower(db.cast(Paper.authors, db.String)).like(f"%{q.lower()}%"),
            ),
        )
        .order_by(Paper.published_at.desc())
        .limit(_LIMIT)
        .all()
    )


def search_topics(user: User, q: str) -> list[Keyword]:
    """Topics from the shared keyword dictionary; each links to the feed."""
    return (
        Keyword.query.filter(Keyword.value.ilike(f"%{q}%"))
        .order_by(Keyword.value)
        .limit(_LIMIT)
        .all()
    )


def register() -> None:
    register_search_section("papers", "scrape/_search_papers.html", search_papers)
    register_search_section("topics", "scrape/_search_topics.html", search_topics)
