"""One reader for request bodies, so a wrong JSON type is a 4xx and not a 500."""

from __future__ import annotations

from typing import Any

from flask import request


def read_payload() -> dict[str, Any]:
    """The JSON object or form fields, with every value a string or None.

    Handlers treat each field as text (`.strip()` and friends). Numbers are
    accepted as their text, so `{"otp_code": 123456}` works. Anything else --
    a list, an object, a boolean, or a body that is not an object at all -- is
    dropped, and the handler answers as if the field were missing. NUL
    characters go too: Postgres cannot store them.
    """
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = request.form.to_dict() if not body else {}
    clean: dict[str, Any] = {}
    for key, value in body.items():
        if isinstance(value, bool):
            continue
        if isinstance(value, int | float):
            value = str(value)
        if value is None:
            clean[key] = None
        elif isinstance(value, str):
            clean[key] = value.replace("\x00", "")
    return clean
