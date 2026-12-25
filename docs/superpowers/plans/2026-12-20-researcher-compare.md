# Araştırmacı Kıyası Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A verified researcher sees their own OpenAlex metrics next to the authors they follow, in one sortable table measured at the same time.

**Architecture:** One batched OpenAlex `/authors?filter=openalex:A1|A2…` request per ≤100 ids, cached per author in Redis for 24h (`author_metrics:{id}`), shared by the dashboard "Yayınlarım" card and the new comparison page. A pure service builds the rows and the rank; a views module renders a page shell plus an HTMX table fragment. An admin system toggle, registered by the module, defaults to on.

**Tech Stack:** Flask 3.1, SQLAlchemy 2, HTMX, Redis, Flask-Babel, pytest.

**Spec:** `docs/superpowers/specs/2026-12-20-researcher-compare-design.md`

## Global Constraints

- "Sen" comes only from `academic.service.verified_orcid(user)` → its `openalex_author_id`. Never an unverified ORCID.
- `user_authors.works_count` / `cited_by_count` snapshots are **not** read by this feature.
- No migration. The page never writes to the database (resolution of the user's own ORCID via the existing `researcher.resolve_openalex_author` is the only write and already exists).
- OpenAlex request: `GET https://api.openalex.org/authors` with `filter=openalex:<id>|<id>…`, `select=id,display_name,works_count,cited_by_count,summary_stats,counts_by_year`, `per_page=100`; `openalex_slot()` before each request; `SourceThrottledError` when it says no. `counts_by_year` order is not guaranteed.
- Cache: key `author_metrics:{openalex_id}`, TTL `24 * 3600`; miss key `author_metrics:miss:{openalex_id}`, TTL `3600`. No Redis → no cache, live call.
- Year columns are calendar years in `BABEL_DEFAULT_TIMEZONE` (Europe/Istanbul); header text shows the year number.
- Toggle key `researcher_compare_enabled`, default **True**. Disabled → both routes 404 and entry links hidden.
- New strings only through the Babel API (TR + EN identity), then `scripts/compile_translations.py` and `scripts/i18n_audit.py`. Never `pybabel extract/update`.
- `app/core/` imports nothing from `app/modules/`.
- Tests patch names on the module that *uses* them (`openalex_source.author_metrics`, `ratelimit._client`).
- Highlight of the "Sen" row is not color-only (marker + bold), numbers right-aligned with tabular figures; read `docs/DESIGN.md` before the template; `tests/core/test_design_system.py` must stay green.

## Review Focus

1. A followed author OpenAlex no longer returns (merged id) → row stays with "—" and a "not found" note, and the next view does not spend a request on it. (Task 3 `test_not_found_id_is_remembered`.)
2. User follows their own ORCID → one row, marked as self, not two. (Task 4 `test_self_followed_appears_once`.)
3. `?group=` of another user's group, or a garbage `?sort=` → 404 / default sort, never another user's data or a 500. (Task 5 `test_foreign_group_is_404`, `test_unknown_sort_falls_back`.)
4. Self has no value for the sort column (OpenAlex down for self only) → no rank sentence, rows with None sort last. (Task 4 `test_none_values_sort_last_and_skip_rank`.)
5. Admin saves the system settings page on a fresh install without touching the new box → feature stays on. (Task 1 `test_default_true_toggle_renders_checked_on_fresh_install`.)

---

### Task 1: System toggles get a per-toggle default

**Files:**
- Modify: `app/core/settings/toggle_registry.py` (`SystemToggle`, `register_system_toggle`)
- Modify: `app/core/settings/routes.py:539-543`
- Test: `tests/core/test_system_toggles.py`

**Interfaces:**
- Produces: `SystemToggle.default: bool = False`; `register_system_toggle(key, *, label, help_text="", credentials_ok=None, missing_credentials_hint="", default=False)`.

- [ ] **Step 1: Write the failing tests** in `tests/core/test_system_toggles.py`, using that file's existing fixtures and admin client pattern:
  - `test_register_accepts_default`: `register_system_toggle("x_on", label="X", default=True)` → `all_system_toggles()[-1].default is True`; a toggle registered without it has `default is False`.
  - `test_default_true_toggle_renders_checked_on_fresh_install`: no `SystemSettings` row for the key; GET `/settings/system` → the checkbox for `x_on` is `checked`.
  - `test_saving_page_keeps_default_true_toggle_on_when_left_checked`: POST the form as rendered (box checked) → `get_system_setting("x_on")` is `True`.
- [ ] **Step 2: Run** `venv/Scripts/python.exe -m pytest tests/core/test_system_toggles.py -q` — Expected: the new tests FAIL (`unexpected keyword argument 'default'`).
- [ ] **Step 3: Implement.** Add the field and the parameter; in `routes.py` fill with `get_system_setting(toggle.key, toggle.default)` and update the comment above it to say module toggles default off unless they declare otherwise. Update the module docstring example list of parameters in `toggle_registry.py` with one line on `default`.
- [ ] **Step 4: Run** the same command — Expected: PASS, existing toggle tests unchanged.
- [ ] **Step 5: Commit** `feat(settings): system toggles can declare a default`.

### Task 2: OpenAlex batched author metrics

**Files:**
- Modify: `app/modules/scrape/sources/openalex_source.py` (new function near `fetch_author`)
- Test: `tests/modules/test_openalex_author_metrics.py` (new)

**Interfaces:**
- Produces: `openalex_source.author_metrics(ids: list[str]) -> dict[str, dict]` — key is the bare id (`"A5023888391"`), value `{"name": str|None, "works_count": int|None, "cited_by_count": int|None, "h_index": int|None, "i10_index": int|None, "by_year": {"2026": int, …}}` (`by_year` keys are strings so the dict survives JSON). Ids absent from the response are absent from the result. Raises `SourceThrottledError` when `openalex_slot()` refuses, and lets `requests` HTTP errors raise (`raise_for_status`). Empty input → `{}` with no request.

- [ ] **Step 1: Write the failing tests**, patching `oa._session` like `tests/modules/test_openalex_citations.py` does and `oa.openalex_slot` to `lambda: True`:
  - `test_one_request_for_many_ids`: 3 ids → exactly 1 GET; `params["filter"] == "openalex:A1|A2|A3"`; `params["per_page"] == 100`; `"summary_stats"` and `"counts_by_year"` in `params["select"]`.
  - `test_maps_fields`: response item `{"id": "https://openalex.org/A1", "display_name": "X", "works_count": 5, "cited_by_count": 40, "summary_stats": {"h_index": 3, "i10_index": 2}, "counts_by_year": [{"year": 2025, "cited_by_count": 9}, {"year": 2026, "cited_by_count": 4}]}` → `result["A1"] == {"name": "X", "works_count": 5, "cited_by_count": 40, "h_index": 3, "i10_index": 2, "by_year": {"2025": 9, "2026": 4}}`.
  - `test_chunks_over_100`: 150 ids → 2 GETs with 100 and 50 ids.
  - `test_missing_id_absent`: ask `["A1","A2"]`, response only has A1 → `set(result) == {"A1"}`.
  - `test_throttled_raises`: `openalex_slot` → False → `SourceThrottledError`, no GET.
  - `test_empty_input_no_request`.
- [ ] **Step 2: Run** `venv/Scripts/python.exe -m pytest tests/modules/test_openalex_author_metrics.py -q` — Expected: FAIL (`AttributeError: author_metrics`).
- [ ] **Step 3: Implement** with `_session.get(_AUTHORS_URL, params=…, headers=_headers(), timeout=_TIMEOUT)`, `_author_id()` for the key, missing `summary_stats` → None values.
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `feat(openalex): batched author metrics`.

### Task 3: Shared per-author metrics cache, used by the researcher card

**Files:**
- Create: `app/modules/scrape/service/author_metrics.py`
- Modify: `app/modules/scrape/service/researcher.py` (counts come from the new module; drop `_cache_get`/`_cache_put` for counts; keep `_missed`/`_mark_miss` for ORCID resolution)
- Modify: `app/modules/scrape/service/__init__.py` (re-export `metrics_for`)
- Test: `tests/modules/test_author_metrics.py` (new); update `tests/modules/test_researcher_profile.py`

**Interfaces:**
- Consumes: `openalex_source.author_metrics` (Task 2), `ratelimit._client`.
- Produces:
  - `author_metrics.CACHE_TTL = 24 * 3600`, `MISS_TTL = 3600`
  - `@dataclass class MetricsBatch: found: dict[str, dict]; not_found: set[str]; failed: bool`
  - `author_metrics.metrics_for(ids: list[str]) -> MetricsBatch` — de-duplicates ids; serves cached ones; skips ids under a miss key (they go to `not_found`); fetches the rest in one call to `openalex_source.author_metrics` (read off the module at call time); caches each found id; writes a miss key for each requested-but-absent id; on any exception (throttle, HTTP, network) returns what the cache had with `failed=True` and writes no miss keys.
  - `researcher_profile(user)` keeps its return shape `{"orcid","openalex_id","works_count","cited_by_count"}`; counts are `metrics_for([author_id]).found.get(author_id, {})`.

- [ ] **Step 1: Write the failing tests** (`_FakeRedis` as in `test_researcher_profile.py`, patched via `monkeypatch.setattr(ratelimit, "_client", lambda: fake)`; fetch patched on `openalex_source.author_metrics` with a call recorder):
  - `test_cached_ids_are_not_fetched`: second `metrics_for(["A1"])` → 1 fetch total; same dict returned.
  - `test_only_uncached_ids_fetched`: A1 cached, ask `["A1","A2"]` → fetch called with `["A2"]` only.
  - `test_not_found_id_is_remembered`: fetch returns `{}` for `["A9"]` → `not_found == {"A9"}`; second call → no fetch, still `not_found == {"A9"}`; fake store has `author_metrics:miss:A9`.
  - `test_failure_returns_cache_and_flags`: A1 cached, fetch raises `RuntimeError` for A2 → `found` has A1, `failed is True`, no miss key for A2.
  - `test_no_redis_still_works`: `_client` → None → fetch called each time, results returned.
  - In `test_researcher_profile.py`: `test_card_and_compare_share_cache`: after `researcher_profile(user)`, `metrics_for([author_id])` makes no fetch. Update existing tests that faked `fetch_author` for *counts* to also fake `openalex_source.author_metrics`; resolution tests keep faking `fetch_author`.
- [ ] **Step 2: Run** `venv/Scripts/python.exe -m pytest tests/modules/test_author_metrics.py tests/modules/test_researcher_profile.py -q` — Expected: new tests FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement** both modules as the Interfaces block says.
- [ ] **Step 4: Run** the same command plus `tests/modules/test_citation_alerts.py` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(researcher): shared per-author metrics cache`.

### Task 4: Comparison service and admin toggle registration

**Files:**
- Create: `app/modules/scrape/service/compare.py`
- Modify: `app/modules/scrape/service/__init__.py` (re-export `build_comparison`, `compare_enabled`)
- Modify: `app/modules/scrape/views/settings_tabs.py` (`_register_system_toggles`: add the toggle)
- Test: `tests/modules/test_researcher_compare.py` (new)

**Interfaces:**
- Consumes: `metrics_for` (Task 3), `verified_orcid`, `researcher.resolve_openalex_author`, `source_prefs.enabled_sources`, `UserAuthor`, `AuthorGroup`, `AuthorGroupMember`, `get_system_setting`, `register_system_toggle(..., default=True)` (Task 1).
- Produces:
  - `SORT_KEYS = ("works_count", "cited_by_count", "h_index", "i10_index", "cited_this_year", "cited_last_year")`, `DEFAULT_SORT = "cited_by_count"`
  - `compare_enabled() -> bool` — `get_system_setting("researcher_compare_enabled", True)`; anything not a bool → True.
  - `@dataclass class Row: name: str; openalex_id: str; is_self: bool; not_found: bool; works_count, cited_by_count, h_index, i10_index, cited_this_year, cited_last_year: int | None`
  - `@dataclass class Comparison: status: str  # "ok" | "no_orcid" | "unresolved" | "openalex_disabled"; rows: list[Row]; rank: int | None; ranked: int; sort: str; year: int; failed: bool; unresolved_follows: int`
  - `build_comparison(user, *, group: AuthorGroup | None, sort: str, today: date) -> Comparison`

Rules the tests pin: emsaller = the user's `UserAuthor` rows with `openalex_id`, active **and** paused; with `group`, only that group's members; rows without `openalex_id` counted in `unresolved_follows`; self's id appears once (self wins); unknown `sort` → `DEFAULT_SORT`; sort descending, ties by name (casefold), None last; `rank` = self's 1-based position among rows whose sort value is not None, `ranked` = that count, `rank=None` when self's value is None; `cited_this_year` = `by_year[str(today.year)]`, `cited_last_year` = `by_year[str(today.year-1)]`, absent year → 0 when the author was found, None when not; `failed` from `MetricsBatch.failed`; ids in `not_found` → `Row.not_found=True`, all metrics None.

- [ ] **Step 1: Write the failing tests** (patch `author_metrics.metrics_for` via the `compare` module's call-time lookup, or `openalex_source.author_metrics` + `_FakeRedis`; enable openalex with `monkeypatch.setenv("SCRAPE_SOURCES", ...)` as other tests do):
  - `test_no_verified_orcid` → `status == "no_orcid"`, no fetch.
  - `test_openalex_disabled` → `status == "openalex_disabled"`.
  - `test_self_and_followed_rows_ranked`: self cited 640, followers 3210/590/180 → order X, self, Y, Z; `rank == 2`, `ranked == 4`.
  - `test_paused_follow_included`.
  - `test_group_limits_set`: group with one member → rows = self + that member.
  - `test_self_followed_appears_once`.
  - `test_unresolved_follow_counted_not_listed`.
  - `test_none_values_sort_last_and_skip_rank`: self not found → self row last, `rank is None`.
  - `test_year_columns_use_today`: `today=date(2026,1,3)`, `by_year={"2026": 2, "2025": 170}` → 2 and 170; found author with no 2026 key → 0.
  - `test_unknown_sort_falls_back` → `sort == "cited_by_count"`.
  - `test_compare_enabled_defaults_true_and_tolerates_garbage`: no row → True; `"abc"` → True; `False` → False.
  - `test_toggle_registered_default_true`: after app creation, the `researcher_compare_enabled` toggle exists with `default is True`.
- [ ] **Step 2: Run** `venv/Scripts/python.exe -m pytest tests/modules/test_researcher_compare.py -q` — Expected: FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement.** Toggle copy: label `"Researcher comparison"`, help `"Let researchers with a verified ORCID compare their OpenAlex metrics with the authors they follow."`, `default=True`, no `credentials_ok`.
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** `feat(compare): comparison service and admin toggle`.

### Task 5: Page, fragment, entry links, translations, docs

**Files:**
- Create: `app/modules/scrape/views/compare.py`
- Create: `app/modules/scrape/templates/scrape/compare.html`, `app/modules/scrape/templates/scrape/_compare_table.html`
- Modify: `app/modules/scrape/routes.py` (import the new views module with the others)
- Modify: `app/modules/dashboard/templates/dashboard/_researcher_card.html`, `app/modules/scrape/templates/settings/_tab_authors.html` (link, shown only when `compare_enabled()` and, on the authors tab, the user has a verified ORCID)
- Modify: `tests/modules/test_scrape_url_map.py` (`EXPECTED` gains the two endpoints)
- Modify: `translations/{tr,en}/LC_MESSAGES/messages.po`, `docs/SCRAPING.md` §15 (new "Araştırmacı kıyası" subsection)
- Test: `tests/modules/test_researcher_compare_ui.py` (new)

**Interfaces:**
- Consumes: `build_comparison`, `compare_enabled`, `SORT_KEYS` (Task 4).
- Produces: endpoints `scrape.researcher_compare` (GET `/profile/compare`) and `scrape.researcher_compare_table` (GET `/profile/compare/table`), both `@login_required`, both read `?group=<int>` and `?sort=<key>`; `group` must belong to `current_user` else 404; disabled → 404. The page renders the group selector and an `hx-get` to the table with `hx-trigger="load"`; only the fragment calls `build_comparison` (with `today` = now in `BABEL_DEFAULT_TIMEZONE`). Sort links in the header are `hx-get` to the fragment with the current group.

Copy (TR in parentheses):
- Title "Comparison" ("Kıyas"); selector "All authors I follow" ("Tüm takip ettiklerim"), "Group: %(name)s" ("Grup: %(name)s")
- Rank: "You rank %(rank)d of %(total)d by %(metric)s." ("%(total)d kişi içinde %(metric)s sıralamasında %(rank)d. sıradasın.")
- Self label "You" ("Sen"); columns "Works" ("Yayın"), "Citations" ("Toplam atıf"), "h-index", "i10-index", "%(year)d citations" ("%(year)d atıf")
- "Not found on OpenAlex" ("OpenAlex'te bulunamadı"); "Numbers could not be fetched right now." ("Sayılar şu an alınamadı."); "%(count)d followed authors are not in the comparison because OpenAlex could not resolve them." ("%(count)d takip edilen yazar OpenAlex'te çözülemediği için kıyasta yok."); "Numbers from OpenAlex, at most 24 hours old." ("Sayılar OpenAlex'ten, en fazla 24 saat önceki hâliyle.")
- Empty states: "Verify your ORCID to compare yourself with the authors you follow." ("Takip ettiğin yazarlarla kıyaslanmak için ORCID'ini doğrula."), "Your profile was not found on OpenAlex." ("Profilin OpenAlex'te bulunamadı."), "OpenAlex is turned off, so no comparison can be made." ("OpenAlex kapalı olduğu için kıyas yapılamıyor."), "Follow authors to compare yourself with them." ("Kıyaslanmak için yazar takip et.")
- Entry link "Compare with authors I follow" ("Takip ettiklerimle kıyasla")

- [ ] **Step 1: Write the failing tests** (`auth_client` pattern from `test_researcher_profile.py`; patch metrics):
  - `test_page_renders_and_does_not_fetch`: GET page → 200, contains `hx-get` to the table URL, metrics fetch not called.
  - `test_table_shows_rows_and_rank`: fragment contains the self marker (`data-testid="compare-self"`), all names, the rank sentence.
  - `test_disabled_is_404`: `set_system_setting("researcher_compare_enabled", False)` → page and fragment 404; dashboard card has no compare link.
  - `test_foreign_group_is_404`.
  - `test_unknown_sort_falls_back`: `?sort=drop_table` → 200.
  - `test_no_orcid_shows_verify_link`: fragment links to the identifiers tab, no table.
  - `test_failed_fetch_shows_notice`.
- [ ] **Step 2: Run** `venv/Scripts/python.exe -m pytest tests/modules/test_researcher_compare_ui.py tests/modules/test_scrape_url_map.py -q` — Expected: FAIL (404 / URL map mismatch).
- [ ] **Step 3: Implement** views, templates (read `docs/DESIGN.md` first), links, URL map entries; add strings with `add_tr.py` from a JSON file; compile; write the SCRAPING.md subsection (what, the toggle, the cache shared with the card, "takvim yılı", not-found handling, no DB writes).
- [ ] **Step 4: Run** the Step 2 command, then `venv/Scripts/python.exe scripts/i18n_audit.py`, `venv/Scripts/python.exe -m pytest tests/core/test_design_system.py -q` — Expected: PASS, audit clean.
- [ ] **Step 5: Commit** `feat(compare): researcher comparison page`.

### Finish

- [ ] `python scripts/ci_local.py` — all 9 steps green, mypy not above 24.
- [ ] Browser check on the dev server: card link → page → table, sort click, group switch, admin toggle off → 404.
