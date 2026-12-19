# Atıf bildirimi Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Doğrulanmış ORCID'i olan araştırmacıya, makalelerine o hafta atıf yapan yeni makaleleri tek bir haftalık uygulama içi bildirimle söylemek.

**Architecture:**
- Her makalenin son işlenmiş atıf sayısı `researcher_work_citations` tablosunda tutulur. Atıf yaptığı bilinen makaleler `known_citations` tablosunda.
- Sayısı artan makale için atıf yapanların tam listesi OpenAlex'ten çekilir ve bilinenlerle karşılaştırılır. Fark bildirilir.
- İlk koşu, kimlik değişimi ve tohumlama sessizdir.
- Haftalık Celery beat, `author_tasks` kalıbıyla, `scrape` kuyruğunda.

**Tech Stack:** Flask 3.1 · SQLAlchemy 2 · Alembic · Celery 5.4 · Flask-Babel · pytest (gerçek Postgres, `create_all`).

**Spec:** `docs/superpowers/specs/2026-12-19-citation-alerts-design.md`

## Global Constraints

- `app/core/` asla `app/modules/`'dan import etmez. Academic, scrape'i import etmez. Scrape, `academic.service.verified_orcid` okur.
- OpenAlex çağrıları `openalex_source.py`'de, modül seviyesi `_session` ile. Her istekten önce `openalex_slot()`; slot yoksa `SourceThrottledError`.
- Arka planda `_()` çağıran her yol `force_locale(recipient_locale(user))` ile sarılır.
- Yeni çeviriler Babel API ile tek tek eklenir. TR ve EN msgid setleri eşit, EN'de çeviri = msgid. **`pybabel extract`/`update` yasak.** Sonra `scripts/compile_translations.py` ve `scripts/i18n_audit.py` koşulur.
- Yeni task modülü hem `app/tasks/__init__.py` import satırına hem `TASK_ROUTES`'a eklenir.
- Migration'ın `down_revision`'ı `b2d4f6a8c0e1`. Yazmadan önce `origin/main` head'ini doğrula; uygulanmış migration'ın ebeveyni değiştirilmez.
- Beat saatleri `BABEL_DEFAULT_TIMEZONE` (Europe/Istanbul) saatiyle, UTC değil.
- Sabitler (spec'ten): sayfa başı 200 · makale listesi en fazla 10 sayfa · atıf listesi en fazla 10 sayfa · koşu başı en fazla 30 makale · mesajda en fazla 10 satır · `title` 512'ye kırpılır · beat pazartesi 03:35.
- Testlerde `SCRAPE_SOURCES` `monkeypatch.setenv` ile verilir. Kullanıcı locale'i testte açıkça ayarlanır.
- Testlerde e-posta ve adresler `example.test`.
- Push'tan önce `python scripts/ci_local.py`.

## Review Focus

1. Tohumlama yarıda düşerse (sayfa 3'te hata), o makalenin kısmi kimlikleri `known_citations`'a yazılmamalı ve `seeded=False` kalmalı. Yoksa eksik kalan kimlikler sonra "yeni" diye bildirilir. → Task 3, `test_seed_failure_writes_nothing`.
2. Aynı atıf yapan makale kullanıcının **iki** makalesine atıf yaparsa iki satır alır, ama bildirimde iki ayrı satır olarak görünmesi doğrudur. Yalnızca aynı `(cited, citing)` çifti tekrarlanmaz. → Task 3, `test_one_citing_work_two_cited_papers`.
3. `add_notification` sonrası `known_citations` yazımı `IntegrityError` verirse (çakışan koşu), koşu düşmemeli. → Task 3, `test_marking_conflict_is_success`.
4. OpenAlex'in `cited_by_count` alanı `null` ya da eksik dönerse 0 sayılmalı, satır yine yazılmalı. → Task 2, `test_counts_treat_missing_count_as_zero`.
5. Doğrulanmış ama `openalex_author_id` boş kullanıcı: tek istek bile yapılmamalı, satır yazılmamalı. → Task 3, `test_unresolved_author_is_skipped`.

---

### Task 1: Tablolar ve migration

**Files:**
- Modify: `app/modules/scrape/models.py` (sona iki model)
- Create: `migrations/versions/c3e5a7b9d1f2_citation_alerts.py`
- Test: `tests/modules/test_citation_alerts_models.py`

**Interfaces:**
- Produces:
  - `ResearcherWorkCitation(id, user_id, identity_key: str(120), openalex_work_id: str(32), title: str(512), cited_by_count: int, seeded: bool, updated_at)`. UNIQUE `uq_rwc_user_work (user_id, openalex_work_id)`, index `user_id`.
  - `KnownCitation(id, user_id, cited_work_id: str(32), citing_work_id: str(32), created_at)`. UNIQUE `uq_known_citation (user_id, cited_work_id, citing_work_id)`.
  - Her iki tabloda `user_id` FK `users.id` `ondelete="CASCADE"`; tipleri mevcut kalıpla (`BigInteger().with_variant(Integer, "sqlite")`).

- [ ] **Step 1: Write the failing test**

```python
def test_known_citation_pair_is_unique(db, a_user):
    db.session.add(KnownCitation(user_id=a_user.id, cited_work_id="W1", citing_work_id="W9"))
    db.session.commit()
    db.session.add(KnownCitation(user_id=a_user.id, cited_work_id="W1", citing_work_id="W9"))
    with pytest.raises(IntegrityError):
        db.session.commit()

def test_work_row_is_unique_per_user(db, a_user):
    # aynı (user_id, openalex_work_id) ikinci kez -> IntegrityError

def test_rows_go_with_the_user(db, a_user):
    # iki tabloya birer satır, kullanıcı silinince (ham DELETE FROM users) satırlar yok

def test_migration_follows_current_head():
    # migration dosyasında revision="c3e5a7b9d1f2", down_revision="b2d4f6a8c0e1"
```

- [ ] **Step 2: Run** `venv python -m pytest tests/modules/test_citation_alerts_models.py -v` → Expected: FAIL, `ImportError: KnownCitation`.
- [ ] **Step 3: Implement the two models in `app/modules/scrape/models.py`.** Tablo adları `researcher_work_citations`, `known_citations`. `seeded` default `False`, `nullable=False`; `cited_by_count` default 0.
- [ ] **Step 4: Write the migration.** `op.create_table` ×2, kısıtlar ve index'ler modelle aynı adlarla. `downgrade` iki tabloyu düşürür.
- [ ] **Step 5: Run** the test file → PASS. Then on a scratch empty DB: `flask db upgrade` → Expected: hatasız, `alembic heads` tek head `c3e5a7b9d1f2`.
- [ ] **Step 6: Commit** `feat(scrape): tables for citation alerts`.

### Task 2: OpenAlex — yazarın makale sayıları ve atıf yapanlar

**Files:**
- Modify: `app/modules/scrape/sources/openalex_source.py` (`works_by_author`'dan sonra)
- Test: `tests/modules/test_openalex_citations.py`

**Interfaces:**
- Produces:
  - `author_work_counts(author_id: str) -> list[dict]`: her öğe `{"id": "W…", "title": str, "cited_by_count": int}`.
  - `citing_works(work_id: str) -> list[dict]`: her öğe `{"id": "W…", "title": str, "year": int | None, "first_author": str | None, "author_ids": list[str]}`.
  - `author_ids` `A…` kısa biçimde. `first_author`, ilk authorship'in `display_name`'i.
  - İkisi de HTTP/ağ hatasını ve `SourceThrottledError`'ı **dışarı atar**, yutmaz. Herhangi bir sayfa düşerse fonksiyon exception atar, kısmi liste dönmez.
  - Geçersiz kimlik (`A`/`W` ile başlamayan) → `[]`, istek yok.
- Parametreler:
  - Sayılar: `filter=author.id:{A}`, `select=id,title,cited_by_count`, `per-page=200`, `cursor=*` (final review: page= replaced by cursor).
  - Atıflar: `filter=cites:{W}`, `select=id,title,publication_year,authorships`, `sort=publication_date:desc`, `per-page=200`, `cursor=*` (final review: page= replaced by cursor).
  - Ortak: sayfa < 200 öğe dönünce ya da 10. sayfada dur. `mailto` varsa eklenir.

- [ ] **Step 1: Write the failing tests** (fake `_session.get` kalıbı `test_author_tracking.py`'deki `_Resp` ile; `openalex_slot` autouse True):

```python
def test_counts_page_until_short_page(monkeypatch):
    # sayfa1: 200 öğe, sayfa2: 3 öğe -> 203 öğe, 2 istek; params["page"] 1 ve 2
def test_counts_stop_at_ten_pages(monkeypatch):
    # her sayfa 200 öğe -> tam 10 istek, 2000 öğe
def test_counts_treat_missing_count_as_zero(monkeypatch):
    # {"id": ".../W5", "title": "T"} -> cited_by_count == 0, id == "W5"
def test_citing_works_shapes_items(monkeypatch):
    # authorships [{"author": {"id": ".../A1", "display_name": "Ada Lovelace"}}, {"author": {"id": ".../A2"}}]
    # -> author_ids == ["A1", "A2"], first_author == "Ada Lovelace", year from publication_year
    # params: filter == "cites:W7", sort == "publication_date:desc", "authorships" in select
def test_citing_works_page_failure_raises(monkeypatch):
    # sayfa1 200 öğe, sayfa2 status 500 -> pytest.raises(requests.HTTPError)
def test_throttled_raises(monkeypatch):
    # openalex_slot False -> pytest.raises(SourceThrottledError), istek yok
def test_invalid_ids_make_no_request(monkeypatch):
    # author_work_counts("X1") == [] and citing_works("") == [], 0 istek
```

- [ ] **Step 2: Run** → FAIL (`AttributeError: author_work_counts`).
- [ ] **Step 3: Implement both functions.** Sayfalama ortak bir özel yardımcıda (`_paged_works(params) -> list[dict]`); kimlik kısaltma için mevcut `_author_id` ve iş kimliği için aynı mantıkla `_work_id`.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(openalex): author work counts and citing works, paged`.

### Task 3: Servis — haftalık kontrol ve bildirim

**Files:**
- Create: `app/modules/scrape/service/citation_alerts.py`
- Modify: `app/modules/scrape/service/__init__.py` (yeniden dışa aktarım)
- Modify: `translations/{tr,en}/LC_MESSAGES/messages.po`
- Test: `tests/modules/test_citation_alerts.py`

**Interfaces:**
- Consumes: Task 1 modelleri; Task 2 `author_work_counts`, `citing_works`; `academic.service.verified_orcid(user) -> UserIdentifier | None` (`.id`, `.verified_at`, `.openalex_author_id`); `service.source_prefs.enabled_sources()`.
- Produces:
  - `check_citations(user: User) -> dict` — `apply_scan_result` sözlüğü: `{"hits": <bildirilen>, "new": <bildirilen>, "sources": {"openalex": n}}`; atlamada `{"reason": "..."}` ("no_verified_orcid", "no_author", "openalex_disabled", "throttled", "fetch_failed").
  - `identity_key(ident) -> str` = `f"{ident.id}:{ident.verified_at.isoformat()}:{ident.openalex_author_id}"`.
  - Sabitler: `MAX_WORKS_PER_RUN = 30`, `MAX_LINES = 10`.
- Çeviriler (TR karşılığıyla):
  - "New citations to your papers" → "Makalelerine yeni atıflar"
  - "and %(count)d more" → "ve %(count)d tane daha"
  - Satır biçimi çevrilmez: `«{citing}» ({first_author}, {year}) → «{cited}»`. Yazar ya da yıl yoksa o parça ve virgül düşer.

Akış spec'teki "Haftalık akış" adım 1–6; orada olmayan tek karar: öz atıf `ident.openalex_author_id in item["author_ids"]`.

- [ ] **Step 1: Write the failing tests.** Fixture: `test_researcher_profile.py` kalıbıyla doğrulanmış ORCID'li kullanıcı (`verify_orcid` + `openalex_author_id="A1"` set), `locale="en"`, `SCRAPE_SOURCES=arxiv,openalex`. `author_work_counts` ve `citing_works` `openalex_source` üzerinde monkeypatch'lenir (sözlük/çağrı sayacı ile).

```python
def test_first_run_is_silent(...):
    # counts: W1=3, W2=0; citing W1: [C1,C2,C3]
    # -> bildirim 0; W1 seeded True count 3; W2 seeded True; known = {C1,C2,C3}
def test_new_citation_is_announced_once(...):
    # tohumlanmış W1=3 {C1..C3}; counts W1=4, citing [C1,C2,C3,C4]
    # -> 1 bildirim, mesajda C4 başlığı; known C4 içerir; count 4
    # ikinci koşu aynı verilerle -> yeni bildirim yok
def test_old_dated_late_citation_is_announced(...):
    # citing listesinde C_old ortada (sıra tarihe göre) ve bilinmiyor -> bildirilir
def test_baseline_citation_is_never_new(...):
    # tohumda C1 var; sayı artınca liste [C9, C1] -> yalnızca C9 bildirilir
def test_self_citation_is_not_announced_nor_retried(...):
    # C5 author_ids ["A1"] -> bildirim yok; known C5 içerir; sonraki koşuda aday değil
def test_new_work_and_lower_count_are_silent(...):
def test_seed_failure_writes_nothing(...):
    # tohumlanmamış W1, citing_works raise -> W1 seeded False, known boş, count değişmez
def test_check_failure_keeps_count(...):
    # tohumlu W1 3->4, citing_works raise -> bildirim yok, count 3
    # sonraki koşu başarılı -> C4 bildirilir
def test_throttled_counts_write_nothing(...):
    # author_work_counts raise SourceThrottledError -> {"reason": "throttled"}, satır yok
def test_identity_change_resets_silently(...):  # iki parametre: yeni yazar id / aynı yazar yeni verified_at
    # eski satırlar silinir, yeni başlangıç, bildirim yok
def test_run_cap_puts_news_first(...):
    # 31 tohumsuz + 1 tohumlu artmış -> citing_works ilk çağrısı artmış olan; toplam 30 çağrı
def test_one_citing_work_two_cited_papers(...):
    # C7 hem W1 hem W2'ye atıf -> mesajda iki satır, known iki satır
def test_marking_conflict_is_success(...):
    # bildirimden önce aynı (W1,C4) known satırını başka session'la ekle -> exception yok, bildirim 1
def test_message_in_recipient_language(...):
    # user.locale="tr", worker EN -> başlık "Makalelerine yeni atıflar"
def test_message_caps_at_ten_lines(...):
    # 12 yeni atıf -> 10 satır + "and 2 more"
def test_unverified_orcid_makes_no_request(...):
def test_unresolved_author_is_skipped(...):
def test_openalex_disabled_is_skipped(...):
```

- [ ] **Step 2: Run** → FAIL (`ModuleNotFoundError: citation_alerts`).
- [ ] **Step 3: Implement `check_citations` and `identity_key`** in `service/citation_alerts.py`.
  - Kuyruk sıralaması: önce `seeded and delta > 0`, büyük delta önde. Sonra `not seeded`. İlk 30 alınır.
  - Teslim sırası: `add_notification` → `known_citations` ekleme. Her satır kendi `commit`'iyle; `IntegrityError` → `rollback` + devam, kalıp `alerts.announce`. → Sayı ilerletme.
  - `openalex_source` fonksiyonlarını çağrı anında modül özniteliği olarak oku (`openalex_source.citing_works(...)`), yoksa monkeypatch tutmaz.
- [ ] **Step 4: Add translations** (Babel API betiği), `compile_translations.py`, `i18n_audit.py` → Expected: audit OK.
- [ ] **Step 5: Re-export** `check_citations` from `service/__init__.py`.
- [ ] **Step 6: Run** test file → PASS.
- [ ] **Step 7: Commit** `feat(scrape): weekly check for new citations to a researcher's papers`.

### Task 4: Haftalık task, beat ve doküman

**Files:**
- Create: `app/tasks/citation_tasks.py`
- Modify: `app/tasks/__init__.py` (import + `TASK_ROUTES`), `app/tasks/schedule.py`
- Modify: `docs/SCRAPING.md` (§15'e "Atıf bildirimi" alt bölümü), `CLAUDE.md` (Bilinen Kısıtlar'a tek satır: kesinliğin `known_citations`'tan geldiği, 2.000 tavanı)
- Test: `tests/tasks/test_citation_tasks.py`

**Interfaces:**
- Consumes: `service.check_citations`, `acquire_user_lock`, `release_user_lock`, `record_scan_run`, `apply_scan_result`, `fan_out(task, user_ids=...)`.
- Produces:
  - `citations.check_for_user(user_id: int, *, trigger: str = "auto", lock_held: bool = False) -> dict`. Gövde `author_tasks.ingest_for_user`'ın birebir kalıbı; lock/scan kind `"citations"`.
  - `citations.check_for_all_users() -> {"queued": n}`. `fan_out(check_for_user, user_ids=<doğrulanmış ORCID'li, silinmemiş, aktif kullanıcı id'leri>)`.
  - Beat girdisi `"citations-weekly"`: `crontab(hour=3, minute=35, day_of_week=1)`.
  - Route: iki task da `{"queue": "scrape"}`.

- [ ] **Step 1: Write the failing tests**

```python
def test_tasks_are_registered():
    assert "citations.check_for_user" in celery_app.tasks
    assert TASK_ROUTES["citations.check_for_all_users"] == {"queue": "scrape"}
def test_weekly_beat_entry():
    s = BEAT_SCHEDULE["citations-weekly"]["schedule"]
    # s.hour == {3}, s.minute == {35}, s.day_of_week == {1}
def test_fan_out_reaches_only_verified(...):
    # doğrulanmış, doğrulanmamış ve silinmiş üç kullanıcı; fan_out monkeypatch -> user_ids == [verified.id]
def test_check_for_user_records_scan_run(...):
    # check_citations monkeypatch -> {"hits":1,"new":1,"sources":{"openalex":1}}
    # ScanRun kind "citations", status "ok"
def test_missing_user_releases_lock(...):
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** the task module, the route entries, the import line and the beat entry. Beat yorumu: pazartesi, yazar takibinden (03:25) sonra, besleme bağlamadan (03:45) önce.
- [ ] **Step 4: Write the docs.** `SCRAPING.md §15` alt bölümü: akış, iki tablo, kesinlik ve 2.000 tavanı, sessiz başlangıç. `CLAUDE.md`'ye tek satır.
- [ ] **Step 5: Run** the new test files plus `tests/modules/test_researcher_profile.py tests/modules/test_orcid_routes.py` → PASS.
- [ ] **Step 6: Run** `venv python scripts/ci_local.py` → Expected: 9/9. mypy sayısı 24'ü aşmaz.
- [ ] **Step 7: Commit** `feat(tasks): weekly citation alerts` (+ ruff/black düzeltmeleri aynı commit'te).
