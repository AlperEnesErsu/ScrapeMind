"""`app/core` never imports `app/modules` (CLAUDE.md rule 1).

Core is reused in projects that have none of these modules. Two files broke the
rule from inside functions, where neither a linter nor an import error showed it.
"""

from __future__ import annotations

import ast
from pathlib import Path

CORE = Path(__file__).resolve().parents[2] / "app" / "core"


def _imported(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
            yield from (f"{node.module}.{alias.name}" for alias in node.names)


def test_core_imports_no_module():
    offenders = {
        str(path.relative_to(CORE))
        for path in CORE.rglob("*.py")
        for name in _imported(ast.parse(path.read_text(encoding="utf-8")))
        if name == "app.modules" or name.startswith("app.modules.")
    }
    assert offenders == set()
