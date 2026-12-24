"""User edit page panels.

Core owns the admin's "edit user" page; a module that keeps something about a
user can show it there, below the form:

    from app.core.users.panel_registry import register_user_panel

    register_user_panel("academic", "academic/_user_panel.html", _user_panel_ctx)

`ctx_builder(user)` returns a dict the template reads as `panel`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class UserPanel:
    template: str
    ctx: dict[str, Any]


_PANELS: dict[str, tuple[str, Callable[[Any], dict[str, Any]]]] = {}


def register_user_panel(
    code: str, template: str, ctx_builder: Callable[[Any], dict[str, Any]]
) -> None:
    """Register a module-owned panel. Idempotent; shown in registration order."""
    _PANELS[code] = (template, ctx_builder)


def user_panels(user: Any) -> list[UserPanel]:
    return [UserPanel(template, ctx_builder(user)) for template, ctx_builder in _PANELS.values()]
