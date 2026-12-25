# Scraping Mimarisi

> ScrapeMind'ın veri toplama katmanı: kaynak adaptörleri, besleme yutma, güvenlik
> katmanları ve zamanlama. PROJECT.md'de "ayrı `SCRAPEMIND.md`'de planlanacak"
> denen doküman budur.

**Kapsam:** `app/modules/scrape/` + `app/tasks/{scrape,feed,digest}_tasks.py`

---

## 1. Genel Akış

```
Beat (schedule.py)
   ├─ 02:45  feeds.ingest_all ──────────► küratörlü RSS → Paper (kind="news")
   ├─ 03:15  scrape.run_for_all_users ─┐
   ├─ 03:45  feeds.link_for_all_users ─┤ fan_out() → kullanıcı başına 1 task
   └─ 07:00  digest.run_for_all_users ─┘
                    │
                    ▼
        scrape.run_for_user(user_id)
                    │
   ┌────────────────┴─────────────────┐
   │ 1. kilit al (Redis SET NX EX)     │
   │ 2. ScanRun aç (record_scan_run)   │
   │ 3. service.scrape_for_user        │
   │ 4. ScanRun kapat + bildirim       │
   └───────────────────────────────────┘
```

`service.scrape_for_user` ([service/scraping.py](../app/modules/scrape/service/scraping.py)) adım adım:

1. `list_user_keywords(user)` — anahtar kelime yoksa `reason="no_keywords"` ile çıkar.
2. `user_enabled_sources(user)` — aktif kaynak yoksa `reason="no_sources"` ile çıkar.
3. `ensure_keyword_translations(...)` — TR terimleri İngilizceye çevirir (aşağıda).
4. Her kaynak için `search_for_keywords(terms, max_results=...)` — **try/except içinde**;
   patlayan kaynak `per_source[name] = -1` sentinel'i alır ve tarama devam eder.
5. `upsert_paper(payload)` → `link_user_paper(user, paper, matched_keyword=...)`.

Dönüş: `{"hits": int, "linked": int, "sources": {name: count}}`.

---

## 2. Kaynak Adaptörü Sözleşmesi

**ABC yok, duck-typed modül var.** Bir adaptör = bir Python modülü:

```python
SOURCE_NAME: str
search(query, *, max_results) -> list[PaperPayload]
search_for_keywords(keywords, *, max_results) -> list[PaperPayload]
```

Orkestratör yalnızca `search_for_keywords`'ü çağırır; `search` tekil sorgu kolaylığıdır.

### `PaperPayload` — tüm kaynakların ortak çıktısı
[`sources/payload.py`](../app/modules/scrape/sources/payload.py) — frozen dataclass:

| Alan | Not |
|---|---|
| `source` | registry anahtarı |
| `external_id` | kaynağa özel id — arXiv `2401.12345v2`, S2 paperId, PMID, RSS GUID |
| `title`, `abstract`, `authors`, `url`, `pdf_url`, `published_at`, `categories` | |
| `kind` | `"news"` (RSS) veya `None` (makale). Default'lu — yeni alan eklerken bu kalıbı izle |

`as_dict()` doğrudan `Paper(**data)`'ya açılır, bu yüzden alan adları modelle birebir olmalı.

### Yeni kaynak ekleme reçetesi

1. `sources/<ad>_source.py` yaz — modül seviyesinde `requests` kullan
   (**testler modülün kendi `requests`'ini monkeypatch'liyor**, bu yüzden ortak bir
   HTTP wrapper'ın arkasına saklama).
2. Rate limit gate'i ekle: `ratelimit.py`'de `<ad>_slot()` + `SCRAPE_RATE_<AD>_*` config.
3. [`sources/__init__.py`](../app/modules/scrape/sources/__init__.py)'de üç satır:
   import · `AVAILABLE_SOURCES[...]` · `SOURCE_META[...]`.
4. `_DEFAULT` string'ine adı ekle, `.env.example`'daki `SCRAPE_SOURCES` satırını güncelle.
5. Test yaz — `tests/modules/test_scrape_sources.py` kalıbı.

**UI değişikliği gerekmiyor.** `source_options()` registry'yi otomatik topluyor,
kaynak seçici kartı kendiliğinden yeni satırı gösteriyor.

### Adaptör metadata'sı neden modülde değil?
`SOURCE_META` registry'de tutuluyor ki adaptörler saf I/O kalsın. Her satır:

```python
{"label", "icon", "desc", "url", "topics": [...], "category": "academic"|"feed"}
```

`topics`, `TOPICS` taksonomisinden (9 anahtar: ai, ml, cs, physics, math, biomed,
social, humanities, general) seçilir ve ilgi-farkında kaynak seçiciyi besler.
`category` de varsayılan davranışı belirler (§5).

---

## 3. Mevcut Kaynaklar

| Anahtar | Tür | Anahtar gerekir mi | Not |
|---|---|---|---|
| `arxiv` | akademik | Hayır | `arxiv` SDK, client-side 3sn gecikme |
| `semantic_scholar` | akademik | Opsiyonel `SEMANTIC_SCHOLAR_API_KEY` | **OR operatörü yok** → anahtar kelime başına 1 istek |
| `pubmed` | akademik | Opsiyonel `NCBI_API_KEY` | esearch→efetch iki adım, OR ile tek sorgu |
| `openalex` | akademik | Opsiyonel `OPENALEX_API_KEY` — canlıda gerekli: anahtarsız IP başına günlük 0,10 USD anonim bütçe (~100 arama) | OR ile tek sorgu; abstract `abstract_inverted_index` (kelime→pozisyon) olarak gelir, düz metne geri çevrilir. **Dergi kalitesinin birincil kaynağı**: gerçek `issn_l` + `cited_by_count` (Faz 5.3) |
| `crossref` | akademik | Hayır (opsiyonel `CROSSREF_MAILTO` → polite pool) | **OR operatörü yok** → anahtar kelime başına 1 istek; `filter=type:…` ile yalnızca okunabilir eser türleri istenir (tablo/şekil DOI'leri `component` olarak gelir, akışa girmez); DOI zorunlu (yoksa kayıt atlanır); abstract JATS XML (`<jats:p>...`) olarak gelir, düz metne çevrilir ve **kısmi** — çoğu yayıncı abstract yüklemiyor, bu kaynağın asıl değeri DOI + metadata zenginleştirme |
| `openai_blog`, `google_ai_blog`, `deepmind_blog`, `huggingface_blog` | besleme | Hayır | Küratörlü, **global** yutulur |
| `youtube_reach` | besleme | Hayır | `yt-dlp` CLI/Python modülü (`sys.executable`), `kind="video"` |
| `github_reach` | besleme | Hayır (`gh` CLI opsiyonel) | `gh` CLI repo araması (`FileNotFoundError` korumalı), `kind="github"` |
| `web_reach` | besleme | Hayır | ScrapeMind `requests` + `net_guard` SSRF koruması, `kind="news"` |
| `youtube_channel` | besleme | Hayır | Abonelik tabanlı — YouTube'un ücretsiz, anahtarsız kanal RSS beslemesi (`feeds/videos.xml?channel_id=`), `rss_source.fetch_feed_conditional` üzerinden; `kind="video"`. Transkript ayrı bir adımda `yt-dlp` ile (video başına bir kez, taramaya dahil değil) çekilir — yt-dlp kurulu değilse veya YouTube isteği engellerse (özellikle datacenter IP'lerinden yaygın) özetsiz zarifçe devam eder |
| `user_feed` | besleme | Hayır | Kullanıcının eklediği özel RSS |
| `scopus` | akademik | **Evet** — `SCOPUS_API_KEY` (+ kampüs dışı `SCOPUS_INSTTOKEN`) | **Yalnızca keşif, varsayılan kapalı.** `abstract` sabit `None` — Elsevier lisanslı içerik saklanmaz; saklanabilir metadata `openalex_source.fetch_by_doi` ile OpenAlex'ten gelir. DOI'si olmayan kayıt atlanır. Anahtar kurum IP'sine bağlı (401/403 ayrı loglanır). Gerekçe ve kalan risk: [ADR-0002](adr/0002-elsevier-discovery-only.md) |
| `epo_ops` | **patent** | **Evet** — `EPO_OPS_KEY` + `EPO_OPS_SECRET` | Dünya çapında (DOCDB), TR dahil. Repodaki **tek OAuth'lu** adaptör: client-credentials → 20dk bearer token, modül seviyesinde cache, 401'de bir kez zorla yenilenip istek tekrarlanır. CQL `or` destekler → tüm anahtar kelimeler **tek istekte**. **Bant genişliği ölçer** (4 GB/hafta), çağrı değil: istek öncesi nominal rezervasyon, yanıt sonrası gerçek boyutla kapanış. 404 = "eşleşme yok" (hata değil). `kind="patent"`, `doi=None` |
| `patentsview` | **patent** | **Evet** — `PATENTSVIEW_API_KEY` | Yalnızca ABD ama çok daha yapılandırılmış: mucit, **hak sahibi**, CPC ayrı nesneler. JSON DSL + `_or` → tek istek. 429'da `Retry-After` **bir kez** ve yalnızca kısaysa beklenir. Hak sahibi `categories`'te `assignee:` önekiyle taşınır (kurum mucit değildir). `kind="patent"`, `doi=None` |

> ⚠️ `rss_source` sözleşmeyi **bilerek** kısmen uygular: `SOURCE_NAME` ve `search()`
> yoktur, `search_for_keywords` sabit `[]` döner. Beslemeler anahtar kelime aramasıyla
> değil, `feed_tasks.ingest_all` ile global olarak yutulur — `[]` dönüşü kaynak
> döngüsü oraya uğrarsa güvenli kalsın diye vardır.

Dağıtım `SCRAPE_SOURCES` env değişkeniyle listeyi kısabilir
(`SCRAPE_SOURCES=arxiv` gibi). Tanınmayan ad `scrape_source_unknown` olarak loglanıp atılır.

> **Patent kaynakları `SCRAPE_SOURCES`'un varsayılanında yer alır ama bu tek başına
> hiçbir şey açmaz.** İki kapı daha var (§5): anahtar yoksa `enabled_sources()` kaynağı
> zaten listelemez, admin `patents_enabled`'ı açmadıysa `effective_source_prefs` her
> kullanıcı için kapalı tutar. Yani anahtarları tanımlamamış bir kurulumda bu iki satır
> hiçbir davranış değiştirmez.

### Patentler neden ayrı bir gecelik tarama?

`patents.ingest_for_all_users` (03:05) akademik taramadan (`scrape.run_for_all_users`,
03:15) **ayrı** bir task ve ayrı bir `ScanRun.kind="patents"` üretir. Gerekçe: patent
kaynakları haftalık bütçeyle ölçülüyor. Tek bir `ScanRun` paylaşılsaydı tükenmiş bir
patent kotası kullanıcının **akademik** taramasını da `partial` işaretlerdi ve durum
satırı anlamını kaybederdi. Patent anahtarı olmayan kurulum tek registry lookup'ıyla
kısa devre yapar, kullanıcı başına task kuyruğa atmaz.

---

## 4. Anahtar Kelime Çevirisi

Kullanıcı ilgi alanını Türkçe yazıyor, kaynaklar İngilizce korpus — "kalp yetmezliği"
hiçbir şey bulmuyordu. `Keyword` ([academic/models.py](../app/modules/academic/models.py))
üç kolon taşır:

- `value_en` — kanonik İngilizce karşılık
- `variants` — ek eşanlamlılar (`["cardiac failure"]`), OR sorgusunu genişletir
- `translated_at` — "zaten İngilizce" no-op'unda bile set edilir, böylece çevrilemeyen
  terim her taramada yeniden denenmez

`Keyword` **global ve tekilleştirilmiş**: bir terim tüm dağıtım için bir kez çevrilir,
sonraki kullanıcı hiçbir maliyet ödemez. Doldurma `service.ensure_keyword_translations`
ile **tarama anında tembel** yapılır — ilgi ekleme senkron yolunda asla LLM çağrısı yok.

---

## 5. Kaynak Seçimi (opt-out modeli)

`service.effective_source_prefs(user)` dört kademeli çözer:

0. Kaynak `requires_admin_optin` taşıyor ve admin açmamışsa → **kapalı**, üstelik
   1. maddedeki açık satır bunu **ezemez** (Faz 5.1).
1. Açık `UserSource` satırı varsa **o kazanır**.
2. Satır yok + `category == "academic"` / `"patent"` → **açık** (geniş kataloglar
   herkese uygun). İstisna: admin opt-in'i olan kaynak, açılmış olsa bile
   **varsayılan kapalı**.
3. Satır yok + `category == "feed"` → kullanıcının sınıflandırılmış konularıyla
   kaynağın `topics`'i kesişiyorsa açık, yoksa kapalı.

**Satırın yokluğu "açık" demek** — bu sayede yeni bir kaynak eklendiğinde mevcut
kullanıcılar etkilenmez ve migration'da satır üretmek gerekmez.

### Kimlik gerektiren ve admin onaylı kaynaklar (Faz 5.1)

Faz 4'e kadar hiçbir kaynak anahtar istemiyordu; "enabled" sadece "dağıtım listeledi"
demekti. Faz 5'in kaynakları (EPO OPS, PatentsView, Scopus) anahtarsız **cevap
veremez** ve cevap veremeyen kaynak `scrape_for_user`'ın `-1` sentinel'ini tetikler —
yani her kullanıcının her gecelik taraması kalıcı olarak `status="partial"` olur.
Anlamı olmayan bir uyarı ikonu, uyarı ikonu olmaktan çıkar.

`SOURCE_META`'da iki **bağımsız** kapı bunu engeller:

| Alan | Etkisi |
|---|---|
| `requires_key: True` + `credentials_ok: Callable[[], bool]` | Anahtar yoksa kaynak `enabled_sources()`'a **hiç girmez** — seçicide, kütüphane filtresinde, `user_enabled_sources`'ta aynı anda görünmez olur |
| `requires_admin_optin: "<SystemSettings anahtarı>"` | Kaynak **listelenir** (admin neyi açtığını görmeli) ama admin açana kadar herkes için zorla kapalı; açıldıktan sonra da varsayılan kapalı |

`credentials_ok` bilinçli olarak **callable**, bool değil: env değişkenleri her çağrıda
okunur (`SCRAPE_SOURCES` presedansı), böylece anahtar ekleyen dağıtımın restart'a
ihtiyacı olmaz. Probe patlarsa "anahtar yok" sayılır — cevap veremeyen bir kontrol,
anahtarın var olduğunun kanıtı değildir.

Admin toggle'ları core'un [`toggle_registry.py`](../app/core/settings/toggle_registry.py)'sine
kaydedilir ([`scrape/routes.py:_register_system_toggles`](../app/modules/scrape/routes.py)).
`app/core/` asla `app/modules/`'dan import etmediği için (CLAUDE.md kuralı 1) core yalnızca
adını bilmediği boolean'ları saklar ve render eder; anlamı — hangi API'yi kapıladığı,
hangi env değişkenine baktığı — modülde durur. **Anahtarın kendisi asla
`SystemSettings`'e yazılmaz** (`value` düz JSON, admin'in okuyabildiği bir tablo);
orada yalnızca boolean vardır.

Konu sınıflandırması `ai_service.classify_user_topics(user)`: önce sözlük hızlı yolu
(`_TOPIC_LEXICON`, kelime sınırı regex'i), tutmazsa tek LLM çağrısı. Sonuç
`UserSettings.settings["topics"]` içinde anahtar kelime seti hash'ine göre cache'lenir.

UI: [`dashboard/_sources_card.html`](../app/modules/dashboard/templates/dashboard/_sources_card.html)
— HTMX `outerHTML` swap, "Sana önerilenler" / "Diğer kaynaklar" gruplaması.

---

## 6. Güvenlik Katmanları

### 6.1 SSRF guard — `net_guard.py`
Kullanıcının verdiği URL'i **sunucu** çekiyor; bu bir request-forgery primitifidir.
`is_public_http_url(url, *, allow_private=False)`:

- şema ∈ {http, https}, port ∈ {80, 443}
- bulut metadata host adları isimle reddedilir (`metadata.google.internal` vb.)
- `getaddrinfo` ile **çözülen tüm adresler** denetlenir: private / loopback /
  link-local / reserved / multicast / unspecified
- `::ffff:127.0.0.1` ve 6to4 gibi IPv6 geçiş adresleri açılıp tekrar denetlenir
- **çözülemeyen host reddedilir** — "unresolvable" asla "sorun yok" demek değil
- hata mesajı bilinçli olarak muğlak (`BLOCKED_MESSAGE`); "bu host 10.0.0.5'e çözüldü"
  demek guard'ı ağ tarayıcısına çevirir

**İki kez çalışır:** besleme eklenirken (hızlı geri bildirim) ve fetch sırasında
**her redirect hop'unda** — DNS arada yeniden yönlendirilebilir. Bu yüzden
`rss_source._get_with_redirects` `allow_redirects=False` ile manuel zincir takip eder.

`FEED_ALLOW_PRIVATE_HOSTS=true` guard'ı tamamen kapatır — **yalnızca yerel geliştirme**.
Test config'i bunu `True` yapar (CI'da dışa DNS yok); guard'ın kendisi çözüm
gerektirmeyen literal IP'lerle ayrıca test edilir.

### 6.2 Rate limit — `ratelimit.py`
Adaptörlerin kendi client-side gecikmeleri worker sayısıyla **çarpılıyor**, bu yüzden
limit dağıtım genelinde Redis'te tutulur: `acquire_slot(bucket, limit, per_seconds,
max_wait=30)` — `INCR` + `EXPIRE` ile sabit pencere.

**Her yerde fail-open**: Redis yoksa veya patlarsa `True` döner. Rate limit bir nezaket
mekanizmasıdır; Redis arızası taramayı tamamen durdurmamalı.

Bucket adı serbest string — host başına limit gerekirse yeni mekanizma yazmaya gerek yok.

### 6.2b Kalıcı haftalık kota — `ratelimit.consume_quota` (Faz 5.1)

Yukarıdaki Redis sayacı **saniye/dakika bazlı bir hız** limitidir ve **fail-open**'dır.
Lisanslı kaynakların kotası ikisine de uymaz:

- **Pencere hafta.** Scopus 20.000 istek/hafta, EPO OPS 4 GB/hafta. Yedi gün yaşaması
  gereken bir Redis anahtarı, Redis'ten istenmeyen bir dayanıklılık sözüdür — burada
  broker olarak yapılandırılmış, restart bütçeyi sessizce sıfırlar.
- **Fail-open yanlış yön.** Cache düştü diye sözleşmeli kotayı aşmak, bir gecelik
  taramayı atlamaktan kötüdür.

Bu yüzden bütçe Postgres'te (`SourceQuotaUsage`, kaynak başına haftada bir satır) durur
ve `consume_quota(name, *, cost=1, bytes_=0)` **fail-closed**'dır: herhangi bir DB
hatasında `False` döner.

- Harcama ve limit kontrolü **tek statement**: `UPDATE ... WHERE used + cost <= limit
  RETURNING id`. Son slot için yarışan iki worker'ın ikisi birden kazanamaz.
- Haftanın ilk harcaması satırı `ON CONFLICT DO NOTHING` ile yaratır.
- İstek ve byte **ayrı eksenler** (EPO bant genişliği, Scopus çağrı ölçer). Bir eksende
  limit `0` ise "burada tavan yok" demektir, "hiç izin yok" değil.
- Pencere **Pazartesi 00:00 UTC** — bilerek `BABEL_DEFAULT_TIMEZONE` değil (§9'daki
  `BEAT_SCHEDULE`'ın aksine): sıfırlama sınırı sağlayıcıya ait ve her worker için aynı
  an olmalı.
- Kota bitince adaptör **`SourceThrottledError` fırlatır**, boş liste dönmez —
  `scrape_for_user` bunu `-1` sentinel'ine çevirir, `ScanRun` `status="partial"` olur.
  Boş liste dönmek kullanıcıya "0 sonuç" diye yalan söyler.

`quota_usage(name)` admin overview'daki kota kartını besler ve **asla patlamaz**.
Bütçesi olmayan kaynaklar panelde hiç listelenmez — anlamsız "0 / 0" satırları admin'e
paneli görmezden gelmeyi öğretir.

### 6.3 Boyut ve süre sınırları
`FEED_FETCH_TIMEOUT` (15sn), `FEED_FETCH_MAX_BYTES` (5 MiB, streaming olarak kesilir),
`_MAX_REDIRECTS=3`. Celery tarafında `CELERY_TASK_SOFT_TIME_LIMIT`/`_TIME_LIMIT` —
soft yakalanabilir, task elindekini commit edebilir.

---

## 7. Besleme Yutma

`fetch_feed_conditional(feed, *, max_entries=40, etag=None, last_modified=None)`
→ `FeedFetchResult(payloads, status, etag, last_modified, http_status, title)`

`status` sözlüğü: `ok | not_modified | blocked | http_error | timeout | too_large | parse_error`.

İki ayrı yol:
- **Küratörlü beslemeler** → `feed_tasks.ingest_all`, global, kullanıcıdan bağımsız.
- **Kullanıcı beslemeleri** → `service.ingest_user_feeds(user)`, `feeds.link_for_user` içinde.

Yutulan haberler otomatik olarak kullanıcıya bağlanmaz; `link_relevant_feed_items`
en fazla 50 bağlanmamış `kind="news"` makaleyi **tek** `ai_service.score_feed_relevance`
çağrısında puanlatır ve ≥60 skorluları bağlar.

### 7.1 Conditional GET

Her iki yol da saklı `etag`/`last_modified`'ı geri gönderir; `not_modified` o beslemeyi
**sıfır parse/upsert maliyetiyle** kısa devre yapar. Nerede saklandıkları farklı:

| Yol | Validator'ların yeri |
|---|---|
| Kullanıcı beslemeleri | `UserFeed.etag` / `UserFeed.last_modified` (satırın kendisi) |
| Küratörlü beslemeler | `system_settings["feed_validators"]` — tek JSON blob, `{feed_key: {etag, last_modified}}`. Küratörlü beslemeler `rss_source.FEEDS`'te modül sabiti, DB satırı yok; birkaç kısa string için tablo (ve migration) açmaya değmez. Bu anahtarı yalnızca `ingest_all` yazar, admin formu sabit alan listesi render ettiği için orada görünmez |

Üç kural, üçü de bilinçli:

1. **Validator'lar upsert'lerden sonra yazılır.** Döngü ortasında patlarsa eski etag
   yerinde kalır ve sonraki koşu tam indirir. Ters sıra, hiç kalıcılaştırılmamış
   öğelerin üzerinden 304'le geçmek demek olurdu.
2. **`ok` olmayan durum (`timeout`, `http_error`, …) saklı validator'a dokunmaz.** Onu
   boş değerle ezmek her hatayı bir sonraki koşuda gereksiz tam indirmeye çevirirdi.
3. **Bir besleme aktifleşince validator'ları temizlenir** (`add_user_feed` ile yeniden
   ekleme, `toggle_user_feed` ile devam ettirme). Ayrıca `add_user_feed`'in doğrulama
   fetch'i **etag'ini saklamaz**: o istek URL'yi doğrular, hiçbir şey yutmaz — etag'i
   saklamak ilk gecelik koşunun 304 alıp beslemeyi kalıcı olarak boş göstermesine yol
   açardı. İlk koşudaki bir tam indirme bunun bedeli.

> `not_modified` özet sözlüğünde **0** olarak görünür, `-1` hata sentinel'i olarak
> değil — `apply_scan_result` `-1`'i `partial` koşuya çeviriyor, oysa 304 tam da
> istediğimiz sonuç.

---

## 8. Kalıcılık ve Tekilleştirme

`service.upsert_paper` **DOI-first** çözer (Faz 4):

1. Normalize edilmiş DOI (`doi.normalize_doi`) ile arar. DOI **yazarken** normalize
   edilir, böylece saklanan biçim her zaman kanonik ve arama düz bir
   `filter_by(doi=...)` — `ilike` taraması değil. Önceki sürüm kaynağın verdiği
   string'i olduğu gibi saklayıp `ilike` ile eşleştiriyordu; bu büyük/küçük harfe
   duyarsızdı ama **prefix'e duyarsız değildi**, yani bir kaynaktan gelen
   `https://doi.org/10.X/Y` ile diğerinden gelen `10.X/Y` yine iki satır üretiyordu.
2. DOI yoksa/tutmazsa `UniqueConstraint("source", "external_id")`.

Eşleşen satır **fill-only** zenginleştirilir (`_enrich`): boş alanlar
(`abstract`, `pdf_url`, `url`, `doi`, `published_at`, `categories`, `authors`) yeni
payload'dan doldurulur, **dolu alan asla ezilmez** — iki kaynağın ikisinde de değer
varken "hangisi doğru" diye karar vermek için elimizde bir dayanak yok, o yüzden ilk
gelen kalır. Boş sayılan şekiller: `None`, boş string, boş liste (`0`/`False` değil).

Sınır olarak kalan durum: gelen DOI bir satırla, gelen `(source, external_id)` ise
**başka** bir satırla eşleşirse DOI kazanır ve zenginleştirilen o olur; diğer satıra
dokunulmaz. İki satırı birleştirmek (`UserPaper` bağlarını taşımak dahil) upsert'in
işi değil — gerçek bir migration ister.

### İki farklı birleştirme kuralı (Faz 5.3)

`_enrich` iki set üzerinde **bilerek farklı** davranır:

| Set | Kural | Neden |
|---|---|---|
| `_ENRICHABLE_FIELDS` | **Fill-only** — boşsa doldur, doluyu asla ezme | İki kaynak da dolu değer veriyorsa hangisinin doğru olduğuna karar verecek dayanağımız yok; ilk gelen kalır |
| `_REFRESHABLE_FIELDS` | **Her zaman güncelle** | Alan zamanla değişen bir şeyi izliyor |

Bugün `_REFRESHABLE_FIELDS` yalnızca `cited_by_count` içeriyor. Atıf sayısı bir
**koşan toplam**; 2019 tarihli bir makale yıllarca atıf almaya devam eder. Fill-only
kuralında ilk bildirilen rakamda donardı — bugün 300 atıfı olan bir makale için sonsuza
kadar "12 atıf" göstermek, hiçbir şey göstermemekten **kötüdür**, çünkü kesin görünür.

İki koruma var: gelen değer `None` ise "bu kaynak söylemedi" demektir ve mevcut gerçek
sayıyı silmez; `0` ise gerçek bir değerdir ve bayat bir sayının yerini alabilir.

`issn_l` fill-only tarafta kalır — bir makalenin dergisi değişmez.

> Bu sete yeni alan eklerken dikkat: yalnızca **açıkça zamana bağlı** alanlar buraya
> girer. Geri kalan her şey için "iki dolu değer arasında galip seçemeyiz" doğru
> varsayılandır.

`ScanRun` her taramayı kaydeder (`status`: `running|ok|partial|skipped|error`;
negatif kaynak sayacı → `partial`, `reason` → `skipped`). UI Celery'yi yoklamak yerine
bu tabloyu okur.

---

## 9. Zamanlama

`BEAT_SCHEDULE` ([app/tasks/schedule.py](../app/tasks/schedule.py)) —
**saatler `BABEL_DEFAULT_TIMEZONE` (Europe/Istanbul) yereldir, UTC değil.**
`enable_utc=True` yalnızca mesaj zaman damgalarını etkiler.

| Saat | Task |
|---|---|
| her dakika | `core.heartbeat` |
| 02:45 | `feeds.ingest_all` |
| 02:55 | `channels.ingest_for_all_users` |
| 03:05 | `patents.ingest_for_all_users` |
| 03:15 | `scrape.run_for_all_users` |
| 03:25 | `authors.ingest_for_all_users` |
| 03:45 | `feeds.link_for_all_users` |
| 04:00 / 04:15 / 04:30 | audit / revoked token / scan run purge |
| 07:00 · Pzt 07:30 | `digest.run_for_all_users` (daily / weekly) |

`fan_out()` kullanıcıları aynı anda kuyruğa atmaz: `countdown = (user_id * 2654435761)
% SCAN_FANOUT_WINDOW_SECONDS` (Knuth hash). **Rastgele değil deterministik** — çünkü
kullanıcıya "sıradaki tarama 03:27" diyoruz ve bunun doğru olması gerekiyor.

Worker ayrımı ([docker-compose.yml](../docker/docker-compose.yml)):
- `worker` — `-Q celery,scrape,llm,ai -c 4`, prefork. `celery` kuyruğu listede **kalmalı**:
  varsayılan kuyruk odur, `TASK_ROUTES`'ta adı geçmeyen her task oradan tüketilir.
- `worker-io` — `-Q io -P threads -c 16`. Besleme çekmek saf ağ beklemesi; hem `requests`
  hem `psycopg2` beklerken GIL'i bırakır, 16 thread 16 yavaş beslemeyi tek proseste
  bindirir. (gevent değil: psycopg2 C eklentisi hub'ı bloklar.)
- `beat` — **tek replika**. Zamanlama yerel dosyada, ikinci beat her şeyi çift tetikler.

`ai` kuyruğu, birinin ekranda beklediği işler içindir (`ai.run_job`): analiz, çeviri,
video özeti, sohbet, istem okuma, yenilik değerlendirmesi. `llm`'den ayrı, çünkü gece
kuyruğa giren özetler bekleyen kullanıcının önüne geçmemeli. Kuyruk ayrı olsa da slotlar
ortak: worker'ın bütün slotları uzun taramalarla doluysa iş yine bekler. Durum `ai_jobs`
tablosunda; sayfa onu yoklar, yenilenince kaldığı yerden sürer. **Worker çalışmıyorsa bu
özellikler sonuç vermez**, sayfa bunu yazar. Kullanıcı başına saatlik sınır
`AI_JOBS_PER_HOUR` (0 = sınırsız). Mantık: `app/modules/scrape/ai_jobs.py`.

---

## 10. Bilinen Sınırlar / Sıradaki İş

| # | Konu | Neden önemli |
|---|---|---|
| 1 | **`doi` üzerinde UNIQUE constraint yok** | Sadece index var. İki worker aynı DOI'yi eşzamanlı ekleyebilir. Bugünkü tek gecelik worker'da pratikte imkânsız; constraint eklemek önce mevcut duplicate'leri temizleyen ayrı bir migration ister |
| 2 | **Satır birleştirme yok** | DOI bir satırla, `(source, external_id)` başka bir satırla eşleşirse DOI satırı kazanır, diğeri olduğu gibi kalır. Birleştirmek `UserPaper` linklerini taşımayı gerektirir — upsert'in işi değil |
| 3 | ~~Conditional GET beslemelerde ölü~~ | **Kapandı.** Her iki yutma yolu da validator'ları round-trip ediyor; kullanıcı beslemeleri `UserFeed` satırında, küratörlü beslemeler `system_settings["feed_validators"]`'te saklıyor. Kurallar ve tuzaklar §7.1'de |
| 3b | YouTube kanal feed'i validator göndermiyor | Ölçüldü: `feeds/videos.xml` yalnızca `Cache-Control: max-age=900` dönüyor, **ETag ve Last-Modified yok**. `UserChannel.etag` bu yüzden hep NULL kalır ve her koşu ~15 girdiyi yeniden indirir. Kolonun boş olması hata değil — düzeltmeye çalışma |
| 4 | RSS'siz site scrape'i yok | Lab/enstitü haber sayfaları erişilemez. Yol haritası: [ADR-0001](adr/0001-headless-browser-yok.md) + HANDOVER §5 |
| 5 | Kanal RSS'i son ~15 videoyu verir | Yeni eklenen kanalın geçmişi geri doldurulmaz. Geçmiş için `youtube_reach` anahtar kelime araması var |
| 6 | Video özeti dil başına cache'lenmez | `VideoSummary` `paper_id` üzerinde tekil (feed'de N+1 olmasın diye) — `PaperAnalysis`'in aksine dil başına satır yok |
| ~~7~~ | ~~`ask_paper` "RAG" değil~~ | **Kapandı (PR #50).** Soru vektörleştirilip kütüphaneden en yakın makaleler bağlama giriyor; PR #108'den beri yalnızca geçerli embedding modelinin vektörleri karşılaştırılıyor |
| 8 | Prior-art araması **hiçbir şey saklamaz** | Tasarım kararı, eksik değil: tek seferlik fikir kontrolleri `papers`'ı kirletmesin (§11). Sonuç kaydedilemez — kullanıcı ilgilendiği patenti kütüphanesine alamaz. İhtiyaç doğarsa çözüm "otomatik kaydet" değil, açık bir "kütüphaneme ekle" butonudur |
| 9 | EPO patent ailesi / hukuki durum kullanılmıyor | OPS bunları veriyor, adaptör yalnızca biblio araması yapıyor. "Aileyi göster" için ayrı bir servis çağrısı gerekir |
| 10 | Canlı patent araması yalnızca başlık+özet tarar | EPO `ti,ab any`, PatentsView `_text_any` — hâlâ böyle. **Faz 8 bunu yerel korpus için kapattı:** son ~3 haftanın ABD patentlerinde istem ve tarifname düzeyinde arama `/patents/search`'te ([PHASE8.md](PHASE8.md)); prior-art sayfası oraya bağlanıyor. Canlı arama dünya çapında ve saklamıyor, yerel korpus ABD ve derin |
| 11 | **Quartile yalnızca seed edilmiş dergiler için var** | `journals` tablosu elle yüklenir (`scripts/seed_journals.py`). Seed çalıştırılmamış bir kurulumda hiçbir kartta rozet çıkmaz — bu bozukluk değil, veri yokluğu. `?quartile=Q1` filtresi de bilinmeyen dergili makaleleri **dışarıda bırakır** (bilerek: "Q1 göster" derginin iddiasıdır) |
| 12 | Crossref'in `issn_l`'i yok | Crossref bir derginin basılı ve elektronik ISSN'ini hangisi bağlayıcı demeden listeler; adaptör ilk geçerli olanı alır. Print/online ayrımı olan dergi iki farklı ISSN altına düşebilir. OpenAlex gerçek `issn_l` verdiği ve fill-only yarışını kazandığı için bu yalnızca Crossref-only kuyruğu etkiler |
| 13a | **Scopus başlığı saklanıyor** | OpenAlex hidrasyonu tutmazsa Elsevier kaynaklı başlık `papers`'ta kalır. Bilinçli, sınırlı ve kayıtlı bir risk — [ADR-0002](adr/0002-elsevier-discovery-only.md) |
| 13b | Yazar takibi yalnızca OpenAlex | OpenAlex'te olmayan bir yazar takip edilemez; ORCID'i olmayan araştırmacı için giriş yolu yok |
| 13 | Atıf sayısı kaynağa göre değişir | `cited_by_count` "en son yazan kaynak kazanır" — OpenAlex ve Crossref farklı sayılar bildirir ve ikisi de kendi içinde doğrudur. Kartta tek bir rakam görünür; hangi kaynaktan geldiği gösterilmez |

Detaylı yol haritası ve gerekçeler: [HANDOVER.md](HANDOVER.md).

---

## 11. Etik Sınırlar

README'deki taahhüt bu katmanın davranış sözleşmesidir:

- Hedef sitelerin `robots.txt`'ine uyulur *(genel sayfa scrape'i eklendiğinde
  zorunlu — şu an yalnızca RSS çekildiği için devrede değil)*
- Rate limit + dağıtık zamanlama ile hedef sunucular yorulmaz
- Mümkün olan her yerde **resmî API** tercih edilir
- Telifli içerik **yeniden yayımlanmaz** — yalnızca özet + kaynağa geri link.
  Video transkriptleri bu yüzden **saklanmaz**: `VideoSummary` yalnızca LLM özetini ve
  `transcript_chars` sayacını tutar, ham metni değil
- X/Twitter kazınmaz: ücretsiz okuma API'si yok ve kazıma ToS ihlali olur
- **Tarayıcı otomasyonu kullanılmaz** — gerekçe ve kararın yeniden açılma koşulu:
  [ADR-0001](adr/0001-headless-browser-yok.md)

### Dergi kalite verisi (Faz 5.3)

- **SJR verisi CC BY-NC ve atıf zorunlu.** Quartile'ın göründüğü her yerde Scimago
  kredilendirilir — rozet tooltip'inde ve kütüphane filtresinin altında. Bu bir nezaket
  değil **lisans şartıdır**; kaldırma.
  Atıf metni: "SCImago, (n.d.). SJR — SCImago Journal & Country Rank".
- **NC şartı canlı bir kısıt.** ScrapeMind ticari olmadığı sürece sorun yok. Proje
  ticarileşirse bu bağımlılık yeniden değerlendirilmeli — buradaki tek veri parçası ki
  ticari bir lisans onu otomatik kapsamaz.
- Veri dosyaları (Scimago CSV, DOAJ CSV) **elle** indirilir, `scripts/seed_journals.py`
  ile yüklenir. Gecelik bir task bunları çekmez: yıllık anlık görüntüler ve ikisinin de
  bir scraper'a gömülmeye değer sabit sürümlü URL'i yok.

### Açık erişim tam metni (Faz 7)

**Okumak ile saklamak ayrı iki sorudur ve bunları karıştırmak bu modülün
engellemek için var olduğu hata.**

- **Getirilebilir mi?** OpenAlex bir `best_oa_location` bildiriyorsa evet.
  O konum tanımı gereği açık, ve getirmek okumaktır. `Paper.oa_url` **yalnızca**
  oradan yazılır — `primary_location` yayıncının konumudur ve rutin olarak
  ödeme duvarının arkasındadır.
- **Saklanabilir mi?** Yalnızca lisans öyle diyorsa. Açık erişim *okumayı*
  düzenler; yeniden dağıtım ayrı bir izindir. **"Bronze" OA** en net örnek:
  yayıncı sayfasında ücretsiz okunur, lisansı yoktur, yeniden yayımlama hakkı
  vermez. CC BY tam tersi.

İzin veren lisansların listesi tek yerde: `fulltext.REDISTRIBUTABLE_LICENSES`.
Listede olmayan her şey — `publisher-specific-oa` ve NULL dahil — "türet ve at"
demektir. Kapı **kapalı fail eder**: tanımadığı bir lisans izin kanıtı değildir.

Saklanmayan durumda `VideoSummary` deseni sürer: metin analiz ve gömme üretmek
için kullanılır, `fulltext_chars` sayacı yazılır, ham metin yazılmaz. Sayacın
ayrı tutulmasının sebebi "41 bin karakter okuduk" ile "hiç bakmadık" arasındaki
farkın boş bir gövdeyle ifade edilememesi.

> ⚠️ **Tam metin araması OA'nın tamamını kapsamaz, kapsayamaz.** Yalnızca
> lisansın saklamaya izin verdiği alt kümede çalışır. Bu bir eksik değil, lisans
> sınırıdır — "zaten açık erişim, indeksleyelim" diye genişletme.

Getirme yolu diğer kullanıcı-URL'li yollarla aynı kapılardan geçer:
`robots.is_allowed` (§11 bunu nezaket değil sözleşme yapıyor),
`robots.host_slot` (bir depoda bin makalemiz varsa arka arkaya bin istek
atılmaz) ve `get_with_redirects` (her hop yeniden doğrulanır). Tarayıcı
otomasyonu yok: JavaScript isteyen bir PDF atlanan bir makaledir (ADR-0001).

### Scopus (Faz 5.4)

- **Elsevier lisanslı içerik kalıcı olarak saklanmaz.** `scopus_source` payload'ı
  yalnızca DOI + başlık + tarih + Scopus'a link taşır; `abstract` sabit `None`'dır.
  Bu bir optimizasyon değil, **lisans kısıtıdır** — "zaten API veriyor, alalım" diye
  değiştirme.
- Saklanabilir metadata `service._hydrate_scopus_payloads` üzerinden OpenAlex'ten gelir.
- **Kalan risk açıkça kayıtlı**: OpenAlex hidrasyonu tutmazsa satırda Elsevier kaynaklı
  bir başlık kalır. Gerekçe, reddedilen alternatifler ve kararın yeniden açılma koşulu:
  [ADR-0002](adr/0002-elsevier-discovery-only.md).

### Yazar takibi (Faz 5.4)

- `UserAuthor.last_work_at` bir **su seviyesi işareti**: gecelik koşu OpenAlex'ten
  yalnızca bu tarihten yeni işleri ister. Olmasaydı üretken bir yazarın tüm kariyeri her
  gece yeniden içeri alınırdı.
- Duraklatmak satırı ve işareti korur; silip yeniden eklemek ikisini de kaybettirir.
- Takip **kimlikle** yapılır (ORCID / OpenAlex id), isimle değil: OpenAlex'te binlerce
  "J. Smith" var ve yanlış eşleşme akışı sessizce başkasının yayınlarıyla doldurur.

### Patentler (Faz 5.2)

- Patent tarifnamesi ve özeti çoğu yargı alanında **resmî yayındır, telif dışıdır** —
  yukarıdaki "yeniden yayımlama" sınırıyla çatışmaz. Yine de kart kaynağa link verir.
- **Prior-art araması hiçbir şey saklamaz** (`service.search_patents_live`). İki gerekçe:
  tek seferlik fikir sorguları kalıcı `papers` tablosunu kirletmemeli, ve EPO'nun
  fair-use şartları hiçbir şey saklamayan bir aramadan memnun. Yalnızca gecelik anahtar
  kelime taraması persist eder.
- **Yenilik değerlendirmesi hukuki tavsiye değildir.** Prompt modele yalnızca verilen
  listeye dayanmasını ve listede olmayan patenti anmamasını söylüyor; sayfa da sonucun
  bir patent vekiliyle doğrulanması gerektiğini açıkça yazıyor. Bu ifadeyi kaldırma —
  kullanıcı bu çıktıya dayanarak başvuru kararı verebilir.

---

## 12. Config Referansı

Tümü `.env.example`'da açıklamalı. Özet:

| Değişken | Default | Ne yapar |
|---|---|---|
| `SCRAPE_SOURCES` | tüm kaynaklar | Dağıtımın aktif kaynak listesi |
| `SEMANTIC_SCHOLAR_API_KEY`, `NCBI_API_KEY` | boş | Opsiyonel, daha yüksek kota |
| `OPENALEX_API_KEY` | boş | `Authorization: Bearer` başlığıyla gider (URL'ye/loglara düşmez). Anahtarsız istekler paylaşımlı anonim günlük bütçeye girer |
| `OPENALEX_MAILTO`, `CROSSREF_MAILTO` | boş | Anahtar değil — "polite pool" için iletişim adresi |
| `SCRAPE_RATE_ARXIV_PER_MIN` / `_S2_PER_5MIN` / `_PUBMED_PER_SEC` | 20 / 100 / 3 | Dağıtım geneli bütçe |
| `SCRAPE_RATE_OPENALEX_PER_SEC` / `_CROSSREF_PER_SEC` | 8 / 5 | Aynı |
| `SCRAPE_RATE_WEB` / `_YOUTUBE` / `_GITHUB` / `_YT_CHANNEL_PER_MIN` | 30 | Aynı |
| `MAX_USER_FEEDS` | 50 | Kullanıcı başına özel besleme |
| `MAX_USER_CHANNELS` | 10 | Kullanıcı başına YouTube kanalı — **yalnızca fallback**, geçerli değer admin panelindeki `max_user_channels` sistem ayarı |
| `CHANNEL_SUMMARY_MAX_PER_RUN` | 5 | Kullanıcı başına gecelik özetlenecek video tavanı |
| `FEED_FETCH_TIMEOUT` / `FEED_FETCH_MAX_BYTES` | 15 / 5 MiB | Besleme çekme sınırları |
| `FEED_ALLOW_PRIVATE_HOSTS` | false | SSRF guard kapatma — **prod'da asla** |
| `SCAN_RUN_RETENTION_DAYS` | 30 | 0 = sonsuza dek sakla |
| `SCAN_FANOUT_WINDOW_SECONDS` | 1800 | Gecelik dağıtım penceresi |
| `LLM_PROVIDER` | `openrouter` | `openrouter` \| `ollama` \| `anthropic` |
| `SCRAPE_QUOTA_<KAYNAK>_WEEKLY` | 0 | Haftalık **istek** bütçesi. 0 = ölçümsüz |
| `SCRAPE_QUOTA_EPO_OPS_WEEKLY_BYTES` | 3 GiB | Haftalık **byte** bütçesi — EPO'nun 4 GB'lık katmanına pay bırakır (aynı anahtar başka bir araçla paylaşılıyor olabilir) |
| `SCRAPE_RATE_EPO_OPS_PER_MIN` / `_PATENTSVIEW_PER_MIN` | 10 / 45 | EPO saniyelik rakam yayınlamıyor; gerçek tavan byte bütçesi |
| `EPO_OPS_KEY` / `EPO_OPS_SECRET` | boş | OAuth2 client-credentials. İkisi birden gerekli |
| `PATENTSVIEW_API_KEY` | boş | `X-Api-Key` header |
| `SCOPUS_API_KEY` / `SCOPUS_INSTTOKEN` | boş | Faz 5.4 — kurum IP'sine bağlı, varsayılan kapalı |

> ⚠️ `SCRAPE_SOURCES`, `SEMANTIC_SCHOLAR_API_KEY` ve `NCBI_API_KEY` **`BaseConfig`'i
> atlar**, doğrudan `os.getenv` ile okunur. Testte `monkeypatch.setitem(app.config, ...)`
> işe yaramaz; `monkeypatch.setenv` kullan. Kota değişkenleri (`SCRAPE_QUOTA_*`) bunun
> **tersine** `_cfg` üzerinden `app.config`'ten okunur — testte `setitem` doğru yoldur.
>
> Anahtar gerektiren kaynakların açık/kapalı durumu env'de değil, admin panelindeki
> `patents_enabled` / `scopus_enabled` sistem ayarlarındadır (§5). Env yalnızca
> **anahtarı** taşır; anahtar yoksa kaynak zaten listelenmez.

## 13. Retrospektif Raporlar (Faz 6)

Digest ile karıştırılmamalı. Digest **kayan bir pencerede**, kullanıcının
feed'ine **zaten düşmüş** `UserPaper` satırlarını özetler. Rapor ise geçmişe
dönük olarak **kaynaktan yeni veri toplar** ve tek seferlik, kullanıcı isteğiyle
üretilir. Zamanlanmış üretimi yoktur, `BEAT_SCHEDULE`'da girdisi yoktur.

Tek tablo (`reports`), iki `kind` — `ScanRun.kind` kalıbının aynısı, DB-level
enum yok:

| `kind` | Girdi (`params`) | Soru |
|---|---|---|
| `topic` | `{"keywords": [...], "years": N}` | "Bu alanda son N yılda ne oldu?" |
| `author_group` | `{"group_id": N, "years": N}` | "Bu yazarlar ne üzerine çalışıyor?" |

### Boru hattı

```
topla → deterministik istatistik → map/reduce LLM → kalıcı rapor → bildirim
```

1. **Toplama** — yalnızca OpenAlex. `works_in_range` (konu) veya
   `works_by_author` (grup). `works_in_range` bu repodaki **ilk çok sayfalı
   adaptör**: `page=` sayfalama, `REPORT_MAX_WORKS = 400` sert tavanı, sayfa
   sayısı tavanı, ve boş/kısa/yeni kayıt getirmeyen sayfada durma — dört
   bağımsız durma koşulu, çünkü tek bir sorgu 90.000+ kayıt döndürebiliyor.
   `cursor=` değil: OpenAlex Aralık 2026'da cursor sayfalamayı anahtarsız
   isteklere kapattı (401); `page=` ilk 10.000 sonuca anahtarsız ulaşıyor ve
   rapor hiçbir zaman 400'den fazlasını istemiyor.
2. **İstatistik omurgası — LLM yok.** `aggregate_works` beş boyutu tek istekle
   sayıyor (`publication_year`, yazar, mekân, konu, OA). Yanıt
   `key_display_name` taşıdığı için isimler ek sorgu gerektirmiyor. Bu katman
   **LLM olmadan da tam çalışır** ve raporun her zaman gösterilebilir yarısıdır.
3. **Map/reduce** — `ai_service.summarize_report_chunk` parça parça özetler;
   sonra `synthesize_report` (konu) veya `synthesize_author_group_report`
   (grup) birleştirir. İkincisi ayrı bir fonksiyondur çünkü şemaları farklı
   sorulara cevap verir: konu raporu **zamana** göre (`timeline`/`emerging`/
   `fading`), grup dosyası **kişiye** göre (`members[].focus`) örgütlüdür.
4. **Kalıcılık** — `stats` (sayısal omurga) ve `sections` (LLM anlatısı) ayrı
   JSON kolonlarında. LLM adımı başarısız olursa `sections` boş kalır,
   `status="partial"` olur ve rapor **yine gösterilir**.

### Üç kural

1. **`upsert_paper` evet, `link_user_paper` HAYIR.** Rapor 400'e kadar eski
   makaleyi `papers` tablosuna yazar ama **hiçbirini kullanıcının Discover
   feed'ine bağlamaz** — aksi hâlde tek bir rapor feed'i yıllar öncesinin
   makaleleriyle doldururdu. Raporda her çalışma DOI/dış URL ile linklenir;
   kullanıcı isterse tek tek kütüphanesine ekler. Bu bir regresyon kapısıyla
   testte kilitlidir.
2. **`stats` LLM'siz üretilir ve yalnız başına yeterlidir.** AI anahtarı hiç
   yokken bile rapor sayısal omurgayla açılır, 500 vermez.
3. **`error` alanına yalnız `type(exc).__name__` yazılır**, istisna mesajı
   değil — mesaj kullanıcının kendi anahtar kelimelerini veya sağlayıcının
   hata metnini taşıyabilir.

### Maliyet sınırları

`MAX_REPORTS_PER_DAY = 3` (kullanıcı başına), `REPORT_MAX_WORKS = 400`,
`REPORT_CHUNK_ITEMS = 25`. Task `llm` kuyruğunda, kullanıcı başına
`acquire_user_lock(user_id, "report")` ile tek eşzamanlı koşu.
OpenAlex haftalık kotaya tabi değildir; tek koruma `openalex_slot()` (8/sn).

### Yazar grupları

`AuthorGroup` + `AuthorGroupMember`, mevcut `UserAuthor` üzerine ince bir
katman — yeni bir yazar tablosu açılmadı.

⚠️ **Gruba eklenen yazar `active=False` açılır.** `active` "yeni yayınlarını
gecelik feed'ime it" demektir; grup üyeliği **rapor içindir**. Duraklatılmış
bir yazarı gruba eklemek onu **yeniden aktifleştirmez** (`follow_author`'ın
`activate` parametresi bunu ayırır) — kullanıcının bilinçli duraklatması
sessizce bozulmamalı.

⚠️ `MAX_USER_AUTHORS = 50` sayımı `active` filtresi kullanmaz, yani **pasif
grup üyeleri de bu tavanı yer**.

İsimle yazar araması `search_authors` ile gelir ve **yalnız aday listesi**
döndürür — seçimi daima kullanıcı yapar. Gerekçe ve kararın yeniden açılma
koşulu: `docs/adr/0003-yazar-isim-aramasi.md`.

### Nav girdisi ayrı migration'da — bilerek

`7b3ce9d10a45` yalnızca menü satırını ekler, `4360c046a92e` şemayı kurar.
Sebebi: `app/core/templates/core/_sidebar.html` nav linklerini korumasız
`url_for(item.endpoint)` ile kurar, dolayısıyla **endpoint'i olmayan bir menü
satırı her sayfayı BuildError'a çevirir**. İkisi ayrı olduğu için şema, route
inmeden de uygulanabilir. Route'suz bir dağıtımda nav migration'ı
uygulanmamalıdır.

---

## 14. İstek Üzerine Konu Araması

**Kapsam:** [`service/live_search.py`](../app/modules/scrape/service/live_search.py) ·
[`query_translit.py`](../app/modules/scrape/query_translit.py) ·
[`views/live_search.py`](../app/modules/scrape/views/live_search.py)

Bu bölümden önce uygulamadaki her arama yerel `papers` tablosuna bakıyordu; o tabloya
da yalnızca birinin ilgi alanı için gecelik tarama getirdiği makaleler giriyordu.
Kimsenin takip etmediği bir konu ("magnezyum bisglisinat") ilgi alanı olarak eklenip
worker koşana kadar bulunamazdı. Yeni yol, kaynakları kullanıcı beklerken sorar.

- **Tek giriş noktası:** üst çubuktaki arama. Yazarken açılan liste yerel eşleşmeleri
  gösterir (değişmedi); **Enter** `/papers/search?q=…` sayfasını açar. Core şablonu
  modül endpoint'ini bilmez — `search_page_url` scrape'in context processor'ından
  gelir, istek bağlamı yokken (worker'da basılan e-posta) `None` olur.
- Sayfa yerel eşleşmelerle **hemen** çizilir; canlı sonuçlar ikinci (HTMX) istekle
  gelir. PubMed + OpenAlex birlikte birkaç saniye sürer.
- **Kaynaklar yalnızca PubMed + OpenAlex** (`LIVE_SOURCES`). arXiv biyomedikal bir
  sorguda İngilizcede bile alakasız sonuç verir; Crossref'te OR yok ve çoğu kayıtta
  özet yok. PubMed bu yolda `sort="relevance"` ile sorulur — gecelik tarama
  `"date"` kullanmaya devam eder.
- **Arama hiçbir şey saklamaz** (`search_patents_live` ile aynı ilke). Sonuçlar DOI'ye,
  sonra noktalama duyarsız başlığa göre birleşir; boş alan diğer kaynaktan dolar.
- **Kütüphaneye ekleme** yalnızca `(source, external_id)` gönderir; sunucu kaydı
  kaynaktan **yeniden çeker** (`openalex_source.fetch_by_id`,
  `pubmed_source.fetch_by_pmid`). Tarayıcının gönderdiği hiçbir alan `papers`'a girmez.
  Gizlenmiş bir makaleyi eklemek gizlemeyi kaldırır.

### Sorgu çevirisi — LLM'siz de çalışır

Sıra: kullanıcının kutuya yazdığı İngilizce → `_KEYWORD_EN_LEXICON` → aynı terimi
takip eden birinin `Keyword.value_en`'i → LLM (yapılandırılmışsa) → **deterministik
kurallar** → yazıldığı gibi. Kullanılan İngilizce ifade her zaman düzenlenebilir bir
kutuda gösterilir; tahminin kaynağı da yazar.

Kurallar ([`query_translit.py`](../app/modules/scrape/query_translit.py)) iki parçadır:
Türkçe bilimsel ödünç sözcüklerin düzenli yazım kaymaları (`-yum`↔`-ium`, `-at`↔`-ate`,
`gli`↔`gly`, `si`↔`ci`, ünlüler arası `z`↔`s`) ve araştırma sorgularının kurulduğu
yerli kelimeler için küçük bir **gövde** sözlüğü ("eksikliği" → deficiency). Her
kelime özgün hâli ve adaylarıyla bir OR grubu olur, gruplar AND'lenir:
`(magnezyum OR magnesium) AND (bisglisinat OR bisglycinate)`. Yanlış aday neredeyse
her zaman var olmayan bir kelimedir ve hiçbir şeyle eşleşmez, yani zararsızdır.
Sözlük gövdeye önekle eşleşir (en uzun gövde önce), bu yüzden Türkçe ekler
("mikrobiyotası", "karbonu", "hücresi") eşleşmeyi bozmaz; kısa kelimeler bir çekim eki
soyulduktan sonra tam eşleşir ("genleri" → gene). Hiçbir kuralın çeviremediği ama
İngilizcede de aynı yazılan kelimeler — büyük harfli ad ya da kısaltma ("Alzheimer",
"CRISPR"), Yunan harfi, ilaç/bileşik sonekli kelime ("metformin") — sorguda olduğu gibi
kalır. Gerisi sorgudan **çıkarılır** (AND'lenirse OpenAlex sıfır döner) ve sayfada
listelenir. Sorguda Türkçe harf ya da bir sözlük eşleşmesi varsa sorgu Türkçe sayılır ve
okunabilen kısmıyla aranır — olduğu gibi gönderilen Türkçe sorgu PubMed'den sıfır döner.
Bu kanıt yoksa ve kelimelerin çoğu okunamıyorsa sorgu İngilizcedir, yazıldığı gibi aranır
("combat stress training" yalnızca `-at` kuralına takılır).

LLM'siz 15 sorguluk ölçümde (PR #157) Türkçe sorgulardan yazıldığı gibi gidenler 10'dan
0'a indi; PubMed her Türkçe sorguda sonuç veriyor. OpenAlex özgün Türkçe kelimeyle de
eşleştiği için Türkçe tezleri sıklıkla üst sıraya koyuyor.

> NCBI ESpell denendi ve bırakıldı: "magnezyum bisglisinat" için
> "magnesium bis glisinat" önerir, bu da iki kaynakta da sıfır sonuç verir.

## 15. ORCID Doğrulama ve Araştırmacı Profili

Tasarım: `docs/superpowers/specs/2026-12-10-orcid-verification-design.md`.

- **Akış:** kimlikler sekmesi → "ORCID ile bağla" →
  `/academic/profile/identifiers/orcid/connect` → orcid.org (`scope=openid`) →
  `/academic/profile/identifiers/orcid/callback`. `state` oturuma bağlı, tek
  kullanımlık, sabit zamanda karşılaştırılır. iD yalnızca sunucunun ORCID token
  uç noktasından aldığı yanıttan gelir; **token'lar saklanmaz ve loglanmaz**.
- **Yapılandırma:** `ORCID_CLIENT_ID`, `ORCID_CLIENT_SECRET`, `ORCID_BASE_URL`
  (`os.getenv`). İkisi de boşsa iki rota 404 verir, düğme görünmez, ORCID elle
  doğrulamasız eklenir. Yerelde `https://sandbox.orcid.org` ve sandbox
  istemcisi; canlı istemci yalnızca HTTPS yönlendirme adresi kabul eder.
- **Sahiplik:** `academic.service.verify_orcid`. Başka hesapta *doğrulanmış*
  aynı iD → ret (hesap birleştirme yok). Başka hesapta *doğrulamasız* → o satır
  silinir, sahibine kendi dilinde bildirim gider, audit `user.identifier_evicted`.
- **Kıyas kuralı:** bir araştırmacıyı sıralayan, karşılaştıran ya da "senin
  yayınların" diyen her kod **yalnızca `verified_orcid(user)`** kullanır.
  Doğrulanmamış bir ORCID herkese ait olabilir; hiçbir sıralamaya girmez.
- **Profil:** `scrape.service.researcher` doğrulanmış ORCID'i OpenAlex yazarına
  bir kez çözer (`user_identifiers.openalex_author_id`), sayıları Redis'te 24 saat
  tutar. OpenAlex hatası doğrulamayı geri almaz; sonraki görüntüleme yeniden dener.
  `academic` `scrape`'i import edemediği için callback,
  `app.extensions["orcid_verified_hooks"]` listesindeki kancaları çağırır.

### Atıf bildirimi

Tasarım: `docs/superpowers/specs/2026-12-19-citation-alerts-design.md`.

- **Ne:** doğrulanmış ORCID'i olan araştırmacıya, makalelerine o hafta atıf yapan
  yeni makaleler tek bir uygulama içi bildirimle gider. Beat pazartesi 03:35,
  `citations.check_for_all_users`, kuyruk `scrape`. Servis
  `scrape.service.citation_alerts.check_citations`.
- **Kesinlik `known_citations`'tan gelir, tarihten değil.** Artan
  `cited_by_count` yalnızca tetikleyicidir; o makaleyi atıf yapanların tam
  listesi (`openalex_source.citing_works`) çekilir ve bilinenlerle
  karşılaştırılır. Geç dizinlenen, eski tarihli atıf da yakalanır; başlangıçta
  var olan atıf hiçbir zaman "yeni" sayılmaz.
- **Sessiz durumlar:** ilk koşu, yeni yayımlanan makale, listesi henüz
  yüklenmemiş makale (`seeded=False`), düşen sayı, kimlik değişimi
  (`identity_key`: kimlik satırı, `verified_at`, OpenAlex yazarı). Öz atıflar
  bildirilmez ama bilinen olarak kaydedilir.
- **Önce teslim, sonra işaret** (PR #71 dersi). Liste çekme ya da sayfalardan
  biri düşerse o makaleye dokunulmaz; sayı ilerlemez, gelecek hafta yeniden
  görülür.
- **Tavanlar:** koşu başına 30 makale (önce haber; bekleyen varsa 5 yer sessiz tohumlamaya ayrılır), liste
  başına 10 sayfa × 200. 2.000'den fazla atıfı olan bir makalede en yeni
  2.000'in ötesi görülmez — bilinen kısıt.

### Araştırmacı kıyası

Tasarım: `docs/superpowers/specs/2026-12-20-researcher-compare-design.md`.

- **Ne:** doğrulanmış ORCID'i olan araştırmacı, kendi OpenAlex ölçülerini
  (yayın, toplam atıf, h-index, i10-index, bu yılın ve geçen yılın atıfı)
  takip ettiği yazarlarla tek tabloda görür: `/papers/profile/compare`. Kıyas
  kümesi bir yazar grubuyla daraltılabilir; gruba alınıp duraklatılan yazarlar
  da kümede. Servis `scrape.service.compare.build_comparison`.
- **"Sen" yalnızca `verified_orcid(user)`'dan gelir.** Doğrulanmamış ORCID'li
  kullanıcı tablo yerine doğrulama bağlantısı görür.
- **Herkes aynı anda ölçülür.** `user_authors`'taki `works_count` /
  `cited_by_count` anlık görüntüleri burada okunmaz (yalnızca takip anında
  yazılıyorlar). Sayılar `openalex_source.author_metrics` ile toplu çekilir
  (`filter=openalex:A1|A2…`, istek başına ≤100 kimlik) ve yazar başına Redis'te
  24 saat tutulur (`scrape.service.author_metrics`, anahtar
  `author_metrics:{id}`). Panodaki "Yayınlarım" kartı da aynı önbelleği okur,
  yani iki sayfa aynı toplam atıfı gösterir.
- **Bulunamayan kimlik** (OpenAlex yazar kayıtlarını birleştirince eski kimlik
  dönmeyebilir) bir saat "bulunamadı" olarak hatırlanır; satır durur, sayılar
  "—". Birleşen kimliği bulup düzeltmek kapsam dışı; bu sayfa veritabanına
  yazmaz. Başarısız çağrı hiçbir şey hatırlamaz, sayfa "şu an alınamadı" der.
- **"Bu yıl" takvim yılıdır** (OpenAlex atıfı yıla göre veriyor), kayan 12 ay
  değil; yıl `BABEL_DEFAULT_TIMEZONE`'a göre.
- **Admin anahtarı** `researcher_compare_enabled`, `/settings/system`'de,
  **varsayılan açık** (`register_system_toggle(..., default=True)`). Kapalıyken
  iki rota 404, bağlantılar gizli.
