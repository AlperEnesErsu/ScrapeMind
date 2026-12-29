"""The feed's single-letter shortcuts, run as the browser runs them.

`j`, `k`, `f` and `n` used to fire whatever else was held down, so Ctrl+F --
find in page -- also starred the selected paper.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

APP_JS = Path(__file__).resolve().parents[2] / "app/core/static/js/app.js"

START = "// Keyboard navigation for feed / library lists"
END = "// Global Toast Notification System"

# Just enough DOM for the block: one card whose favourite button counts clicks.
HARNESS = """
let clicks = 0, onKey;
const button = { click: () => { clicks += 1; } };
const card = {
  classList: { add() {}, remove() {} }, setAttribute() {}, focus() {}, scrollIntoView() {},
  querySelector: () => button,
};
globalThis.document = {
  querySelectorAll: () => [card],
  addEventListener: (type, fn) => { if (type === 'keydown') onKey = fn; },
};
%s
const press = (key, extra = {}) =>
  onKey({ key, target: { tagName: 'BODY' }, preventDefault() {}, ...extra });
press('j');
press('f', %s);
console.log(clicks);
"""


def _favourite_clicks(event: dict) -> int:
    source = APP_JS.read_text(encoding="utf-8")
    block = source[source.index(START) : source.index(END)]
    out = subprocess.run(
        ["node", "-e", HARNESS % (block, json.dumps(event))],
        capture_output=True,
        text=True,
        check=True,
    )
    return int(out.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
@pytest.mark.parametrize(
    ("event", "clicks"),
    [
        ({}, 1),
        ({"ctrlKey": True}, 0),
        ({"metaKey": True}, 0),
        ({"altKey": True}, 0),
        ({"target": {"tagName": "SELECT"}}, 0),
    ],
)
def test_f_stars_a_paper_only_when_pressed_alone(event, clicks):
    assert _favourite_clicks(event) == clicks
