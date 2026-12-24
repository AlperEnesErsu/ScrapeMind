"""Each vulnerability the dependency audit skips, held to the reason it is skipped."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_nothing_uses_the_vulnerable_part_of_pillow():
    """CVE-2026-137940 is a crash in ImageMath, ignored because it is unused."""
    users = [
        str(path.relative_to(ROOT))
        for folder in ("app", "scripts")
        for path in (ROOT / folder).rglob("*.py")
        if "ImageMath" in path.read_text(encoding="utf-8")
    ]
    assert users == []
