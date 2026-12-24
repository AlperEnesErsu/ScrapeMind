"""Topbar search registry.

Same shape and reasoning as `core/settings/tab_registry.py`: core owns the
search box, modules add the kinds of thing it can find. Core searches users,
roles and menu entries itself; a module registers the rest:

    from app.core.search.registry import register_search_section

    register_search_section("papers", "scrape/_search_papers.html", search_papers)

`search(user, q)` returns the matching rows, already limited to what that user
may see. `template` renders them, with the rows in `results`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SearchSection:
    code: str
    template: str
    search: Callable[[Any, str], Sequence[Any]]


@dataclass(frozen=True)
class SectionResults:
    template: str
    results: Sequence[Any]


_SECTIONS: dict[str, SearchSection] = {}


def register_search_section(
    code: str, template: str, search: Callable[[Any, str], Sequence[Any]]
) -> None:
    """Register a module-owned group of results. Idempotent; shown in
    registration order, above core's own groups."""
    _SECTIONS[code] = SearchSection(code=code, template=template, search=search)


def search_sections(user: Any, q: str) -> list[SectionResults]:
    """Every registered section that found something for this user."""
    found = []
    for section in _SECTIONS.values():
        results = section.search(user, q)
        if results:
            found.append(SectionResults(template=section.template, results=results))
    return found
