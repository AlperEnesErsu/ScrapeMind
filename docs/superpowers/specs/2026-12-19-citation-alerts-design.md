# Atıf bildirimi ("makalen atıf aldı") — tasarım

Tarih: 19 Aralık 2026 · Durum: onaylandı · Plan: `docs/superpowers/plans/2026-12-19-citation-alerts.md`

## Niyet ve neden

ORCID doğrulaması (PR #165) bir kullanıcının hangi OpenAlex yazarı olduğunu
kesinleştirdi. Bu iş o bilgiyi araştırmacı için ilk düzenli değere çevirir:
makalelerine yeni atıf geldiğinde **kimin atıf yaptığını** ona söylemek.
Araştırmacı için asıl değerli olan bu; atıf yapan makaleyi okuyabilir ya da
kütüphanesine ekleyebilir.

ORCID tasarımında bu iş "ikinci adım" diye açıkça ertelenmişti
(`2026-12-10-orcid-verification-design.md`, Hedef olmayanlar).

## Kullanıcının verdiği kararlar

- **İçerik: atıf yapan makaleler.** Bildirim hangi makalenin, kimin, hangi yıl,
  kullanıcının hangi makalesine atıf yaptığını listeler. Yalnızca sayı farkı
  seçilmedi.
- **Sıklık: haftalık.** Atıflar bir hafta birikir, tek toplu bildirimle gider.
- **Yöntem: sayı farkı tetikler, liste karşılaştırması bulur.** Bkz. Yaklaşımlar.
- **Kesinlik: tam.** Atıf yapan makalelerin kimlikleri saklanır. Hiçbir atıf iki
  kez bildirilmez, hiçbiri kaybolmaz. Bedeli: çok atıflı makalelerde daha fazla
  istek ve büyüyen bir tablo. Ucuz/yaklaşık yol reddedildi (bkz. Yaklaşımlar).

## Hedefler

1. Doğrulanmış ORCID'i olan ve OpenAlex yazarına çözülen her kullanıcı haftada
   en fazla **bir** bildirim alır. Bildirim o hafta makalelerine atıf yapan yeni
   makaleleri listeler.
2. **Hiçbir atıf iki kez bildirilmez.**
3. **Hiçbir yeni atıf sessizce kaybolmaz.** Bu, geç dizinlenen ve eski tarihli
   atıflar için de geçerli. Başarısız bir kontrol, gelecek hafta aynı farkı
   yeniden görür. İstisna: 2.000'den fazla atıfı olan tek bir makalede tavanın
   ötesindeki atıflar; bkz. Akış adım 5.
4. **Geçmiş atıflar hiç bildirilmez.** Kapsam: ilk koşu, yazar değişimi ve
   yeniden doğrulama. Bu durumlarda mevcut atıflar sessizce "bilinen" olarak
   kaydedilir.

## Hedef olmayanlar

- **E-posta.** İlk sürümde yalnızca uygulama içi bildirim var.
- Atıf yapanları `papers`'a yazmak ya da akışa eklemek.
- Doğrulanmamış ORCID'ler. Kural: `academic.service.verified_orcid(user)`.
- Takip edilen başka yazarların (`UserAuthor`) atıfları.
- Sayı **azalınca** bildirim (OpenAlex birleştirmeleri). Sessizce kaydedilir.
- Bildirim aç/kapat ayarı.
- **Elle tetikleme** (buton, rota, admin eylemi). Yalnızca haftalık beat.

## Anti-hedefler

- Geçmiş atıfların toplu bildirimi.
- Aynı atıfın tekrar tekrar bildirilmesi.
- Worker'ın dilinde bildirim. `force_locale(recipient_locale(user))` zorunlu.
- OpenAlex bütçesini akademik taramayla aynı anda tüketmek.

## Yaklaşımlar

| Yaklaşım | Artı | Eksi | Karar |
|---|---|---|---|
| **1. Sayı farkı + tam liste karşılaştırması** | Kesin. İstek, yalnızca sayısı artan makaleler için harcanır. | Başlangıçta her atıflı makale için liste çekilir (200 atıf = 1 istek). Bilinen-atıf tablosu büyür. | **Seçildi** |
| 1b. Sayı farkı + "en yeni N" | Ucuz | Başlangıçta liste yoksa eski atıflar "yeni" görünür. Geç dizinlenen eski tarihli atıf "en yeni N"e girmez ve kaybolur. | Reddedildi (builder check buldu, kullanıcı kesin yolu seçti) |
| 2. Tarih penceresi | Sayı tablosu gerekmez | "Son eklenen" filtresi ücretli. Yayın tarihine göre pencere, geç dizinlenen atıfı kaybettirir. | Elendi |
| 3. Atıf yapanları `papers`'a yazmak | Mevcut altyapı | Akışı kirletir | Elendi |

## Tasarım

### Veri

İki tablo da scrape modülünde, çünkü OpenAlex orada. Scrape academic'i
(`verified_orcid`) okur; tersi yasak (kural 1).

**`researcher_work_citations`** — kullanıcının makaleleri, makale başına bir satır.

| Kolon | Not |
|---|---|
| `id` | PK |
| `user_id` | FK `users.id`, `ondelete=CASCADE`, index |
| `identity_key` | Bu satırların ait olduğu kimlik: `"{identifier_id}:{verified_at iso}:{openalex_author_id}"`. Kullanıcının güncel kimliğinden farklıysa kullanıcının **tüm** satırları silinir (iki tabloda da) ve yeniden başlangıç alınır. Bu, yazar değişimini, kaybedilip geri alınan doğrulamayı ve başka ORCID'e geçişi tek kuralla kapatır; academic'e kanca gerekmez. |
| `openalex_work_id` | `W…` kısa biçim |
| `title` | 512'ye kırpılır |
| `cited_by_count` | Son **işlenmiş** sayı |
| `seeded` | Bool. Bu makalenin atıf yapanlar listesi bilinen tabloya yüklendi mi? |
| `updated_at` | |
| UNIQUE | `(user_id, openalex_work_id)` |

**`known_citations`** — bir makaleye atıf yaptığı bilinen makaleler, bildirilmiş
ya da başlangıçta sessizce kaydedilmiş.

| Kolon | Not |
|---|---|
| `id` | PK |
| `user_id` | FK `users.id`, `ondelete=CASCADE` |
| `cited_work_id` | Kullanıcının makalesi |
| `citing_work_id` | Atıf yapan makale |
| `created_at` | |
| UNIQUE | `(user_id, cited_work_id, citing_work_id)` |

Tekil kısıt, iki koşu çakışırsa son korumadır. Çakışmada `IntegrityError`
başarıdır; kalıp `alerts.announce` ile aynı.

### OpenAlex çağrıları

İkisi de `openalex_source.py`'ye eklenir. Modül seviyesindeki `_session`
kullanılır (kural 7). Her istekten önce `openalex_slot()` çağrılır; slot yoksa
`SourceThrottledError` atılır.

- `author_work_counts(author_id) -> list[{"id","title","cited_by_count"}]`
  - `filter=author.id:A…`, `select=id,title,cited_by_count`, `per-page=200`.
  - `cursor=*` ile (sayfa numarası değil: bağlı sıralamada atlama/tekrar yapar) en fazla **10 sayfa** (2.000 makale). Tekrarlanan kimlik atılır.
- `citing_works(work_id) -> list[{"id","title","year","first_author","author_ids"}]`
  - `filter=cites:W…`, `select=id,title,publication_year,authorships`.
  - `sort=publication_date:desc`, `per-page=200`.
  - `cursor=*` ile en fazla **10 sayfa** (2.000 atıf). Tekrarlanan kimlik atılır.
  - Sayfalardan biri düşerse **tümü** düşer: exception. Kısmi liste, eksik
    kimlikleri "yeni" sandırırdı.

### Haftalık akış, kullanıcı başına

1. **Koşul.** `verified_orcid(user)` yok, `openalex_author_id` boş ya da
   OpenAlex `enabled_sources()`'ta kapalıysa atla. Yazar çözümü burada
   denenmez; o `researcher.py`'nin işi.
2. **Kimlik kontrolü.** Güncel `identity_key` hesaplanır. Saklı satırların
   anahtarı farklıysa kullanıcının iki tablodaki satırları silinir.
3. **Sayılar.** `author_work_counts` çağrılır. Düşerse kullanıcının koşusu
   **hiçbir şey yazmadan** biter.
4. **Satır uzlaştırma.**
   - Satırı olmayan makale: mevcut sayısıyla eklenir. Sayı 0 ise
     `seeded=True`, değilse `seeded=False`. Bildirim yok.
   - Sayı düştü: yeni sayı yazılır. Bildirim yok.
5. **İş kuyruğu.** Bu koşuda en fazla **30** makalenin listesi çekilir.
   - Öncelik 1: `seeded=True` ve sayısı artmış makaleler. Haber bunlarda; delta'sı
     büyük olan önce gelir.
   - Öncelik 2: `seeded=False` makaleler. Bunlar sessiz başlangıç yüklemesi.
   - Her makale için `citing_works` çağrılır:
     - **Tohumlama** (`seeded=False`): tüm kimlikler `known_citations`'a
       yazılır, `seeded=True` olur, sayı güncel değere ilerler. **Bildirim yok.**
     - **Kontrol** (`seeded=True`, sayı arttı): listedeki ama `known_citations`'ta
       olmayan kimlikler "yeni" sayılır. Öz atıflar elenir; öz atıf demek,
       `author_ids` içinde kullanıcının `openalex_author_id`'si var. Kalanlar
       bildirim adayıdır.
     - Çağrı düşerse o makaleye dokunulmaz: sayı ilerlemez, satır yazılmaz.
       Gelecek hafta yeniden denenir.
   - Kuyrukta kalanlara dokunulmaz, gelecek hafta sıraları gelir. İlk başlangıç
     birkaç haftaya yayılabilir; bu sessizdir ve kabul edildi.
   - Tavan etkisi: 2.000'den fazla atıfı olan makalede liste en yeni 2.000 ile
     sınırlı. Bu yüzden ötesi her iki koşuda da görünmez; tutarlıdır ama
     eksiktir. Bilinen kısıt (Hedef 3 istisnası).
6. **Önce teslim, sonra işaret** (PR #71 dersi).
   - Aday varsa önce tek bir `add_notification` gönderilir.
   - Sonra `known_citations`'a yazılır: adaylar **ve** elenen öz atıflar.
     Öz atıflar da yazılır, yoksa her hafta yeniden "yeni" görünürlerdi.
   - Sonra kontrol edilen makalelerin sayısı ilerler.
   - İşaretleme düşerse en kötü sonuç, gelecek hafta tekrar bildirimdir.
     Ters sıra, atıfı sessizce kaybettirirdi.
   - Aday yoksa bildirim gönderilmez, ama satırlar ve sayılar yine yazılır.

### Bildirim metni

`force_locale(recipient_locale(user))` içinde üretilir.

- **Başlık:** "New citations to your papers" / "Makalelerine yeni atıflar".
- **Mesaj:** en fazla **10 satır**, yayın yılı en yeniden başlayarak:
  `«atıf yapan başlık» (İlk Yazar, 2026) → «senin makalen»`.
- Fazlası tek satır: "and N more" / "ve N tane daha".
- `Notification` düz metin tutuyor, bağlantı alanı yok. Kullanıcı panel
  kartındaki "Yayınlarım"dan OpenAlex yazar sayfasına gider.

### Zamanlama ve altyapı

- **Task'lar:** `app/tasks/citation_tasks.py` içinde
  `citations.check_for_user` ve `citations.check_for_all_users`.
  - `app/tasks/__init__.py` import satırına ve `TASK_ROUTES`'a eklenir.
  - Kuyruk `scrape`. OpenAlex bütçesi `author_tasks` ile aynı gerekçeyle
    bu kuyrukta.
- **Kalıp:** `author_tasks.ingest_for_user` ile aynı.
  - Sıra: kullanıcı koruması → kilit (tür `"citations"`) → `record_scan_run`
    → sonuç → `self.retry` → kilidi bırak.
  - Durum panelinde görünür.
  - Kilit, olası çakışmalara karşı durur.
- **Fan-out:** yalnızca doğrulanmış ORCID'i olan kullanıcı id'leri. Tek
  indeksli sorgu.
- **Beat:** pazartesi 03:35, `BABEL_DEFAULT_TIMEZONE` saatiyle.
  Yazar takibinden (03:25) sonra, besleme bağlamadan (03:45) önce.
- **Servis:** `app/modules/scrape/service/citation_alerts.py`.
  `service/__init__.py`'den yeniden dışa aktarılır.
- **Migration:** iki tablo. Yazmadan hemen önce `origin/main`'in head'ine
  bakılır (CLAUDE.md).

### Testler (davranış)

- İlk koşu: sayılar ve tohumlama yazılır, bildirim **yok**.
- Tohumlanmış makalenin sayısı arttı ve listede yeni bir kimlik var: bildirilir.
  İkinci koşuda aynı kimlik **yeniden bildirilmez**.
- **Eski tarihli ama yeni dizinlenen atıf bildirilir.** Liste sırası tarihe
  göre; kimlik listede ortada. 1b'yi bozan durum.
- Başlangıçta var olan atıf, sayı artınca **"yeni" diye bildirilmez**.
- Öz atıf bildirilmez ve sonraki koşuda yeniden aday olmaz.
- Yeni makale ve azalan sayı bildirim üretmez.
- `citing_works` sayfa 2'de düşerse: bildirim yok, sayı ilerlemez, satır
  yazılmaz. Sonraki koşuda bildirilir.
- `openalex_slot` False: hiçbir satır yazılmaz.
- `identity_key` değişti: eski satırlar gider, yeni başlangıç alınır, bildirim
  yok. İki ayrı test: yazar değişimi, aynı yazarla yeniden doğrulama.
- 30 makale tavanı: öncelik 1 önce işlenir, kalanlara dokunulmaz.
- Bildirim alıcının dilinde: TR kullanıcı, EN worker.
- 10'dan fazla aday: mesaj "ve N tane daha" ile biter.
- Doğrulanmamış ORCID: hiç istek yapılmaz.
- Beat girdisi var. `app/tasks/__init__.py` task'ı kaydediyor.

## Builder'a bırakılanlar

- Mesajdaki yazar biçimi; kısa olan seçilsin.
- Fan-out sorgusunun biçimi.
- Tavan sabitlerinin adları.

## Kapsam dışı, sonraki adaylar

- Haftalık e-posta özetine "yeni atıflar" bölümü.
- Bildirimde bağlantı (`Notification`'a URL alanı).
- Geçmiş atıfları listeleyen "Atıf yapanlar" sayfası.
