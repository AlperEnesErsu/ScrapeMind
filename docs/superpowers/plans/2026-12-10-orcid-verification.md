# ORCID Verification Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a user prove an ORCID is theirs through ORCID OAuth. A verified claim evicts an unverified one held by another account. The verified ORCID resolves to the user's OpenAlex author record, and its numbers are shown.

**Architecture:**
- The OAuth client and the ownership rules live in `app/modules/academic/` (`orcid_oauth.py` + `service.py` + routes).
- The OpenAlex side (resolving the author id, cached counts) lives in `app/modules/scrape/`, because `academic` must not import `scrape`.
- No tokens are stored. The iD comes only from the server-side token response.

**Tech Stack:** Flask 3.1, SQLAlchemy 2 + Alembic (Flask-Migrate), `requests`, Flask-Babel, Redis (optional cache), pytest.

**Spec:** `docs/superpowers/specs/2026-12-10-orcid-verification-design.md`

## Global Constraints

- `app/core/` never imports `app/modules/`. `app/modules/academic/` must not import `app/modules/scrape/`; `scrape` may import `academic`.
- Config is read with `os.getenv`: `ORCID_CLIENT_ID`, `ORCID_CLIENT_SECRET`, `ORCID_BASE_URL` (default `https://orcid.org`; local `https://sandbox.orcid.org`). The flow is enabled only when ID and secret are both non-empty.
- OAuth scope is `openid`. The authorize URL is `{ORCID_BASE_URL}/oauth/authorize` and the token URL is `{ORCID_BASE_URL}/oauth/token`.
- Never store access, refresh or id tokens. Never take the iD from a query parameter.
- Keep `uq_id_type_value` as is. Ownership conflicts are solved by eviction on verification.
- New translation strings are added with the Babel API (`read_po` / `cat.add` / `write_po(sort_output=False, sort_by_file=False)`), never with `pybabel extract` or `pybabel update`. The EN catalog uses identity translations. Then run `python scripts/compile_translations.py`.
- Background text goes through `force_locale(recipient_locale(user))`.
- Before adding a migration, run `flask db heads` on current `origin/main`. Use that single head as `down_revision`.
- Tests never reach orcid.org or api.openalex.org. Monkeypatch `requests.post` in `orcid_oauth` and `openalex_source.fetch_author` where it is used.
- Use `example.com` / `example.test` addresses and fake ORCIDs such as `0000-0002-1825-0097` (ORCID's documented example).
- Run `python scripts/ci_local.py` before pushing.

## Review Focus

1. **User presses "Deny" on orcid.org.** The callback arrives with `error=access_denied` and no `code`. Expected: the identifiers tab shows "ORCID connection was cancelled." and nothing changes. Covered by a Task 3 test.
2. **Stale or replayed callback.** The `state` is missing, already used, or comes from another session. Expected: rejected with a flash; no token request is made. Covered by a Task 3 test.
3. **The token response has no `orcid`, or a malformed one.** Expected: treated as a failed exchange (`OrcidExchangeError`); nothing is stored. Covered by a Task 2 test.
4. **OpenAlex down or throttled at verification time.** Expected: verification still succeeds, `openalex_author_id` stays NULL, and the next profile view retries. Covered by a Task 4 test.
5. **Flow not configured.** Expected: the connect and callback routes 404, the button is hidden, and manual add keeps working unverified. Covered by a Task 3 test.

---

### Task 1: Ownership rules — `verify_orcid`, `verified_orcid`, column

**Files:**
- Create: `migrations/versions/<new>_identifier_openalex_author.py`
- Modify: `app/modules/academic/models.py` (`UserIdentifier`)
- Modify: `app/modules/academic/service.py`
- Test: `tests/modules/test_orcid_verification.py`

**Interfaces:**
- Produces:
  - `UserIdentifier.openalex_author_id: str | None` (column `String(32)`, nullable).
  - `academic.service.verified_orcid(user) -> UserIdentifier | None` returns the user's verified ORCID row, or None.
  - `academic.service.verify_orcid(user, orcid: str) -> OrcidVerifyResult`.
  - `OrcidVerifyResult` is a dataclass: `identifier: UserIdentifier | None`, `error: str | None` (a msgid), `evicted_user_ids: list[int]`, `already_verified: bool`.

- [ ] **Step 1: Write failing tests** in `tests/modules/test_orcid_verification.py` (`db` + two users created in a fixture, emails `@example.test`):
  - `test_verify_new_orcid_is_stored_verified`: `res.identifier.is_verified is True`, `res.identifier.verified_at is not None`, `res.error is None`.
  - `test_verify_upgrades_own_unverified_row`: the same row id becomes verified, and the count stays 1.
  - `test_verify_evicts_other_users_unverified_claim`: user B holds it unverified. After A verifies, B's row is gone, `res.evicted_user_ids == [b.id]`, and B has one `Notification`.
  - `test_eviction_notice_is_in_the_evicted_users_language`: B has `locale="en"`. The notification title equals the EN msgid `"Your ORCID was removed"`.
  - `test_verify_refused_when_verified_elsewhere`: B holds it verified. Then `res.error == "This ORCID is already verified on another account."` and B's row is untouched.
  - `test_verify_twice_is_idempotent`: `res.already_verified is True`.
  - `test_verify_rejects_malformed_orcid`: `"1234"` gives `res.error == "Value does not match the expected format."`.
  - `test_verified_orcid_ignores_unverified`: returns None while the user has only an unverified ORCID.
- [ ] **Step 2: Run, expect failures.** `venv/Scripts/python.exe -m pytest tests/modules/test_orcid_verification.py -q`. Expected: ImportError / FAIL.
- [ ] **Step 3: Implement.**
  - Add the column and the migration: `op.add_column("user_identifiers", sa.Column("openalex_author_id", sa.String(32), nullable=True))`, with the matching `drop_column` in downgrade.
  - Add `verified_orcid` and `verify_orcid` to `service.py`.
  - Normalize the iD with the module's existing ORCID regex from the `identifier_types` row. Do not import `scrape.openalex_source.normalize_orcid`.
  - Evict through `db.session.delete`.
  - Send the notice with `app.core.models.notification.add_notification` inside `force_locale(recipient_locale(evicted_user))`. Title `_("Your ORCID was removed")`; message `_("%(orcid)s was verified by its owner on another account and removed from yours.", orcid=...)`.
  - Audit logging is not done here; the route does it (Task 3).
- [ ] **Step 4: Run tests, expect PASS.** Also run `flask db upgrade` on an empty DB through `ci_local` later; for now `pytest tests/modules/test_orcid_verification.py -q` passes.
- [ ] **Step 5: Commit** `feat(academic): ORCID ownership rules — verify, evict unverified claims`.

### Task 2: ORCID OAuth client

**Files:**
- Create: `app/modules/academic/orcid_oauth.py`
- Test: `tests/modules/test_orcid_oauth.py`

**Interfaces:**
- Produces:
  - `orcid_configured() -> bool`.
  - `authorize_url(state: str, redirect_uri: str) -> str`.
  - `exchange_code(code: str, redirect_uri: str) -> dict` returns `{"orcid": str, "name": str | None}`.
  - `class OrcidExchangeError(Exception)`.
  - Module-level `requests` is used, so tests monkeypatch `orcid_oauth.requests.post`.

- [ ] **Step 1: Write failing tests:**
  - `test_not_configured_without_both_values`: set only the ID env var; `orcid_configured()` is False.
  - `test_authorize_url_shape`: the result starts with `"https://sandbox.orcid.org/oauth/authorize?"` (env `ORCID_BASE_URL` set to the sandbox), and the parsed query contains `client_id`, `response_type=code`, `scope=openid`, `redirect_uri` and `state`.
  - `test_exchange_returns_orcid_and_name`: a fake `post` returns `{"orcid": "0000-0002-1825-0097", "name": "Josiah Carberry", "access_token": "x"}`. The result equals `{"orcid": "0000-0002-1825-0097", "name": "Josiah Carberry"}`. Assert the fake received `data["grant_type"] == "authorization_code"` and a `timeout`.
  - `test_exchange_rejects_missing_or_bad_orcid`: responses `{}` and `{"orcid": "abc"}` raise `OrcidExchangeError`.
  - `test_exchange_network_error_raises`: `requests.RequestException` becomes `OrcidExchangeError`.
  - `test_exchange_http_error_raises`: status 400 raises `OrcidExchangeError`.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.**
  - POST to `{base}/oauth/token` with `Accept: application/json` and timeout 15.
  - Validate the `orcid` value against `^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$`.
  - Never log the response body.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(academic): ORCID OAuth client (openid scope, no tokens kept)`.

### Task 3: Connect/callback routes and identifiers tab UI

**Files:**
- Modify: `app/modules/academic/routes.py`
- Modify: `app/modules/academic/templates/settings/_tab_identifiers.html`
- Modify: `app/modules/academic/service.py`. `add_identifier` gets the error msgid `"This ORCID is registered on another account but not verified. Connect with ORCID to claim it."` when the type is orcid, the holder is unverified and `orcid_configured()` is true.
- Modify: `.env.example` (three placeholders and a sandbox note)
- Modify: `translations/{tr,en}/LC_MESSAGES/messages.po`
- Test: `tests/modules/test_orcid_routes.py`

**Interfaces:**
- Consumes: `verify_orcid` and `OrcidVerifyResult` (Task 1); `orcid_configured`, `authorize_url`, `exchange_code` and `OrcidExchangeError` (Task 2).
- Produces:
  - Endpoint `academic.orcid_connect`, `GET /profile/identifiers/orcid/connect`.
  - Endpoint `academic.orcid_callback`, `GET /profile/identifiers/orcid/callback`.
  - Both are login-required and redirect to `url_for("settings.workspace", tab="identifiers")` with a flash.

- [ ] **Step 1: Write failing tests** (`auth_client`, with env vars set through `monkeypatch.setenv`):
  - `test_connect_redirects_to_orcid_with_state`: 302; the Location starts with the configured base `/oauth/authorize`; the session holds `orcid_oauth_state` equal to the `state` in the URL.
  - `test_callback_verifies_and_audits`: set the session state; monkeypatch `routes.exchange_code` to return the example ORCID. Then call `GET /…/callback?code=c&state=<s>`. The response redirects, the row is verified, an `AuditLog` row with action `"user.identifier_verified"` exists, and the session state is cleared.
  - `test_callback_logs_eviction`: another user holds the ORCID unverified. An `AuditLog` row with action `"user.identifier_evicted"` exists.
  - `test_callback_rejects_bad_state`: state mismatch; `exchange_code` is never called (the fake raises if called); the flash contains `"ORCID connection could not be verified. Please try again."`.
  - `test_callback_state_is_single_use`: a second call with the same state is rejected.
  - `test_callback_access_denied`: `?error=access_denied&state=<s>`; the flash is `"ORCID connection was cancelled."`; no row.
  - `test_callback_exchange_failure`: `OrcidExchangeError` gives the flash `"ORCID could not be reached. Please try again later."`.
  - `test_routes_404_when_not_configured`: env vars unset; both endpoints return 404, and the identifiers tab HTML does not contain `data-testid="orcid-connect"`.
  - `test_tab_shows_connect_button_when_configured`: `data-testid="orcid-connect"` is present.
  - `test_manual_add_of_held_orcid_suggests_connect`: B holds it unverified, A adds it manually; the response contains the new msgid's text.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement the routes.**
  - State: `secrets.token_urlsafe(32)`, stored in `session["orcid_oauth_state"]`, popped on the callback, compared with `hmac.compare_digest`.
  - `redirect_uri = url_for("academic.orcid_callback", _external=True)` in both routes.
  - Audit with `log_action`, where `changes={"orcid": ..., "method": "orcid_oauth"}`:
    - `user.identifier_verified` on success;
    - `user.identifier_evicted` once per evicted user;
    - `user.identifier_verify_failed` on a bad state or exchange error.
  - Rate-limit the connect route with the existing `limiter` (`"10 per minute"`).
  - Template:
    - show a "Connect with ORCID" button (`data-testid="orcid-connect"`, a plain link to `academic.orcid_connect`) when `orcid_configured()`, passed in through `_identifiers_ctx`;
    - show the "Unverified" badge for orcid rows too, not only email;
    - change the help text to say that ORCID is verified through orcid.org.
  - Add the new msgids to TR/EN.
- [ ] **Step 4: Run the tests plus `python scripts/i18n_audit.py`; expect PASS and OK.**
- [ ] **Step 5: Commit** `feat(academic): connect with ORCID — OAuth routes and identifiers tab`.

### Task 4: Researcher profile from the verified ORCID

**Files:**
- Create: `app/modules/scrape/service/researcher_profile.py`
- Modify: `app/modules/scrape/service/__init__.py` (re-export)
- Modify: `app/modules/academic/routes.py`. In the callback, after a successful verification, call the hook `current_app.extensions.get("orcid_verified_hooks", [])`, so `academic` does not import `scrape`.
- Modify: `app/modules/scrape/routes.py` (register the hook at blueprint setup)
- Modify: `app/modules/scrape/views/settings_tabs.py` (the `own_orcids` filter and the profile context)
- Modify: `app/modules/scrape/templates/settings/_tab_authors.html`
- Modify: `app/modules/dashboard/routes.py` + `dashboard/for_you.html` (card)
- Modify: `app/modules/academic/templates/settings/_tab_identifiers.html`. Add a "My papers" link when `i.openalex_author_id`, through `url_for('scrape.live_author', author_id=i.openalex_author_id)`, guarded by `'scrape.live_author' in url_map_endpoints` or a context flag.
- Test: `tests/modules/test_researcher_profile.py`

**Interfaces:**
- Consumes: `verified_orcid(user)` (Task 1); `openalex_source.fetch_author(orcid) -> dict | None` (existing: keys `id`, `works_count`, `cited_by_count`).
- Produces:
  - `resolve_openalex_author(ident: UserIdentifier) -> str | None` stores `ident.openalex_author_id` and returns it. Returns None on failure or when the source is disabled, without raising.
  - `researcher_profile(user) -> dict | None` returns `{"orcid", "openalex_id", "works_count", "cited_by_count"}` or None. Counts may be None.
  - Cache: Redis key `researcher_profile:{openalex_id}`, TTL 86400 s, via `ratelimit._client()`. No Redis means no cache.

- [ ] **Step 1: Write failing tests:**
  - `test_resolves_and_stores_author_id`: a fake `fetch_author` returns `{"id": "A5000000001", "works_count": 12, "cited_by_count": 340}`; `ident.openalex_author_id == "A5000000001"`.
  - `test_openalex_failure_keeps_verification`: `fetch_author` raises. `resolve_openalex_author` returns None, the row stays verified, and the column stays NULL.
  - `test_profile_retries_resolution_when_missing`: the column is NULL and the next `researcher_profile` call resolves it.
  - `test_profile_none_without_verified_orcid`: only an unverified ORCID gives None.
  - `test_profile_none_when_openalex_disabled`: `enabled_sources` is monkeypatched on `service.source_prefs` without openalex; returns None and `fetch_author` is not called.
  - `test_own_orcids_lists_only_verified`: the authors tab context `own_orcids` excludes an unverified ORCID.
  - `test_dashboard_card_shows_counts`: `GET /?lang=en` contains `data-testid="researcher-card"`, `"12"` and `"340"`.
  - `test_dashboard_card_absent_without_verified_orcid`.
  - `test_callback_runs_resolution_hook`: after the Task 3 happy path, the stored `openalex_author_id` is set (fake `fetch_author`).
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.**
  - The card follows `docs/DESIGN.md` (type scale, no emoji). It shows works count, citations and a "My papers" link.
  - Strings: `"Your researcher profile"`, `"Papers"`, `"Citations"`, `"My papers"`, added TR/EN.
- [ ] **Step 4: Run the tests and the i18n audit; expect PASS.**
- [ ] **Step 5: Commit** `feat(scrape): researcher profile from the verified ORCID`.

### Task 5: Comparison rule, docs, full verification

**Files:**
- Modify: `app/modules/dashboard/routes.py`. `verified_identifier_count` stays as is, since it already counts `is_verified`; with ORCID verifiable it becomes meaningful. No code change unless a test shows otherwise.
- Modify: `docs/SCRAPING.md` or `docs/HANDOVER.md`: a short section on the ORCID verification flow, the env vars, sandbox vs production, and the rule "only `verified_orcid()` may feed any ranking or comparison".
- Modify: `CLAUDE.md` "Bilinen Kısıtlar": one line pointing to that rule.

- [ ] **Step 1:** Add the doc sections.
- [ ] **Step 2:** `python scripts/ci_local.py`. Expected: `All 9 step(s) passed`.
- [ ] **Step 3: Manual sandbox run (needs the user's sandbox client in `.env`).** Connect with ORCID, then:
  - confirm that orcid.org returns to the callback;
  - confirm the identifiers tab shows Verified and "My papers";
  - confirm the dashboard card shows counts.
  - If no sandbox client is available, report this step as not done.
- [ ] **Step 4: Commit** `docs: ORCID verification flow and the verified-only comparison rule`, then open the PR.
