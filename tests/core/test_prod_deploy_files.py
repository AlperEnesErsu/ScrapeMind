"""The production compose file, image and env template, checked as text.

Nothing else reads these files before a real deployment does. All three were
broken at once: the database image had no pgvector, so migrations stopped on
first boot; beat could not write its schedule file, so no periodic task ever ran;
and with no .dockerignore the image carried .env.prod in a layer.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _db_image(compose: str) -> str:
    match = re.search(r"^  db:\n(?:    .*\n)*?    image: (\S+)", compose, re.M)
    assert match, "no db service image found"
    return match.group(1)


def test_production_database_image_is_the_one_dev_and_ci_use():
    prod = _db_image(_read("docker/docker-compose.prod.yml"))
    assert prod == _db_image(_read("docker/docker-compose.yml"))
    assert prod in _read(".github/workflows/ci.yml")


def test_beat_writes_its_schedule_where_the_app_user_can():
    dockerfile = _read("docker/Dockerfile")
    owned = re.search(r"chown -R app:app (.+)", dockerfile).group(1).split()
    for path in ("docker/docker-compose.prod.yml", "docker/docker-compose.yml"):
        schedule = re.search(r"app\.tasks beat -s (\S+)", _read(path))
        assert schedule, f"{path}: beat has no -s, it would write to root-owned /app"
        assert schedule.group(1).rsplit("/", 1)[0] in owned


def test_secrets_stay_out_of_the_image():
    ignored = _read(".dockerignore").splitlines()
    assert ".env" in ignored
    assert ".env.*" in ignored


def test_env_template_names_what_the_app_reads():
    template = _read(".env.prod.example")
    assert re.search(r"^APP_BASE_URL=https://", template, re.M)
    assert re.search(r"^RATELIMIT_STORAGE_URI=redis://", template, re.M)
    # An active list here silently switched off every source it did not name.
    assert not re.search(r"^SCRAPE_SOURCES=", template, re.M)


def test_the_celery_transport_accepts_the_installed_redis_client():
    """kombu checks this only when a worker starts, and exits if it disagrees."""
    from importlib.metadata import requires, version

    from packaging.requirements import Requirement

    needed = [Requirement(r) for r in requires("kombu") or []]
    redis = [r for r in needed if r.name == "redis" and r.marker.evaluate({"extra": "redis"})]
    assert redis, "kombu no longer declares a redis extra"
    assert all(r.specifier.contains(version("redis")) for r in redis)
    assert re.search(r"^kombu\[redis\]==", _read("requirements.txt"), re.M)
