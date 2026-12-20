# Araştırmacı kıyası — tasarım

Tarih: 2026-12-20 · Durum: taslak, onay bekliyor

## Niyet

Doğrulanmış ORCID'i olan araştırmacı, kendi yayın ve atıf sayılarını **kendi
seçtiği emsallerle** — takip ettiği yazarlarla — tek tabloda görür. Panoya
bakan kişi araştırmacının kendisidir (yönetici ya da bölüm başkanı değil).
Amaç: hesabın akademisyene kendi konumunu gösteren bir değer üretmesi ve
hafif bir rekabet duygusu.

Bu, park edilmiş "kurum panosu / araştırmacı kıyası" fikrinin ilk adımıdır.
Temeli hazır: ORCID doğrulama (#165), kıyas kuralı (`verified_orcid`), atıf
bildirimi (#168).

## Hedefler

1. `Sen` satırı + takip edilen yazarlar, aynı anda ölçülmüş sayılarla tek
   tabloda. Sütunlar: yayın sayısı, toplam atıf, h-index, i10-index, bu yılın
   atıfı, geçen yılın atıfı.
2. Sütuna göre sıralama; araştırmacının o sıralamadaki yeri ("12 kişi içinde
   3."). Varsayılan sıralama: toplam atıf.
3. Kıyas kümesi bir yazar grubuyla daraltılabilir (Faz 6 `AuthorGroup`):
   "Tüm takip ettiklerim" / "Grup: …".
4. Admin panelinden aç/kapat.

## Hedef olmayanlar

- Uygulama kullanıcılarının birbiriyle sıralanması (seçenek A). Kullanıcı
  sayısı büyüyünce B'nin üstüne isteğe bağlı katman olarak düşünülecek.
- Kurum / bölüm üyeliği (seçenek C). Kurum bilgisi doğrulanamıyor.
- Geçmiş saklama, zaman içinde grafik, "sıralamanda değişiklik" bildirimi.
- LLM ile yorum.

## Anti-hedefler (çalışsa bile başarısızlık)

- **Doğrulanmamış ORCID'in `Sen` satırı olması.** `Sen` yalnızca
  `academic.service.verified_orcid(user)` → `openalex_author_id`'den gelir.
- **Bayat sayıyla taze sayının kıyaslanması.** `user_authors` tablosundaki
  `works_count` / `cited_by_count` anlık görüntüleri bu sayfada
  **kullanılmaz**; yalnızca takip anında yazılıyorlar.
- **Sayfanın OpenAlex'i beklemesi.** Tablo, panodaki "Yayınlarım" kartı gibi
  ayrı bir HTMX parçası olarak yüklenir.
- Takip edilen yazarı, sayısı alınamadığı için sessizce tablodan düşürmek —
  satır kalır, sayılar "—".

## Yaklaşımlar

| Yol | Ne | Artı | Eksi | Karar |
|-----|----|------|------|-------|
| 1. Eldeki anlık görüntüler | `user_authors` sütunları | En küçük iş | Bayat, iki ölçü, adil değil | Elendi |
| **2. Açılışta toplu çekim** | OpenAlex'ten tek istekte ≤100 yazar, Redis 24 saat | Herkes aynı anda ölçülür; h-index ve yıllık atıf gelir; migration yok | OpenAlex çökük + önbellek boşsa sayılar yok | **Seçildi** |
| 3. Haftalık arka plan yenileme | Beat görevi + yeni sütunlar | Hızlı, OpenAlex'ten bağımsız | En büyük iş; bakılmayan sayfa için istek; bir haftaya kadar gecikme | Elendi |

Kullanıcı 2'yi seçti. Gerekçe: kıyas yalnızca herkes aynı anda ölçülünce
anlamlı; mevcut "Yayınlarım" kartı da aynı kalıpta (canlı + 24 saat önbellek).

## Kararlaştırılan nasıl

### Veri

- **OpenAlex toplu isteği** (canlı doğrulandı, 2026-12-20):
  `GET /authors?filter=openalex:A1|A2|…&select=id,display_name,works_count,cited_by_count,summary_stats,counts_by_year&per_page=100`.
  `summary_stats` → `h_index`, `i10_index`. `counts_by_year` → yıl başına
  `cited_by_count`; **sırası garanti değil**, yıla göre aranır.
- Yeni adaptör fonksiyonu `openalex_source.author_metrics(ids) -> dict[id, dict]`.
  Her istek öncesi `openalex_slot()`; kısıtlanırsa `SourceThrottledError`.
  100'den fazla kimlik 100'lük parçalara bölünür.
- **Önbellek yazar başına**: Redis anahtarı `author_metrics:{openalex_id}`,
  24 saat. Yalnızca önbellekte olmayanlar istenir. Redis yoksa önbelleksiz canlı
  çağrı (researcher kartıyla aynı davranış).
- **İstek başarılı ama bir kimlik yanıtta yok** (OpenAlex yazar kayıtlarını
  birleştirir; eski kimlik dönmeyebilir) — benim kararım: o kimlik
  `researcher.py`'deki gibi `MISS_TTL` (1 saat) boyunca "bulunamadı" olarak
  önbelleğe yazılır, her görüntülemede paylaşılan bütçeyi harcamaz. Satır
  durur, sayılar "—", satırda "OpenAlex'te bulunamadı" notu. Birleşen kimliği
  bulup `user_authors`'a geri yazmak **kapsam dışı**; bu sayfa veritabanına
  yazmaz.
- **`Sen` iki yerde aynı sayıyı gösterir** — benim kararım: panodaki
  "Yayınlarım" kartı (`researcher.researcher_profile`) de aynı
  `author_metrics:{id}` önbelleğini okur/yazar; eski `researcher_profile:{id}`
  anahtarı bırakılır. Aksi hâlde iki ayrı 24 saatlik saat yüzünden kart ve
  kıyas sayfası farklı toplam atıf gösterebilir.
- **"Bu yıl" takvim yılıdır**, kayan 12 ay değil — OpenAlex yıla göre veriyor.
  Sütun başlıkları yılı açıkça yazar ("2026 atıf", "2025 atıf"); yıl
  `BABEL_DEFAULT_TIMEZONE`'daki bugünden alınır. Ocak başında bu yılın sütunu
  doğal olarak küçüktür; geçen yıl sütunu bu yüzden var.

### Kıyas kümesi

- `Sen`: `verified_orcid(user)` ve onun `openalex_author_id`'si
  (`researcher.resolve_openalex_author`). Yoksa tablo yok (aşağıda boş durumlar).
- Emsaller: kullanıcının `user_authors` satırlarından `openalex_id`'si dolu
  olanlar — **duraklatılmış (`active=False`) olanlar dahil**; gruba alınan
  yazarlar duraklatılıyor (Faz 6) ve kıyastan düşmemeliler.
- Grup filtresi seçilince yalnız o grubun üyeleri + `Sen`.
- Kullanıcı kendi ORCID'ini de takip ediyorsa aynı OpenAlex kimliği bir kez,
  `Sen` olarak görünür.
- `openalex_id`'si olmayan takipler tabloya girmez; altta tek satır: "N yazar
  OpenAlex'te çözülemediği için kıyasta yok."

### Sayfa

```
Kıyas                                  [Tüm takip ettiklerim ▾]
Sen, takip ettiğin 11 yazar içinde toplam atıfta 3. sıradasın.

                Yayın  Toplam atıf  h-index  i10  2026 atıf  2025 atıf
Prof. X            84        3.210       28   61        410        520
► Sen              27          640       14   19        150        170
Dr. Y              31          590       12   15         95        130
…
Sayılar OpenAlex'ten, en fazla 24 saat önceki hâliyle.
```

- Sütun başlığına tıklamak sıralar (sunucu tarafı, `?sort=` + `?group=`;
  beyaz liste). Eşit değerlerde sıra isme göre.
- Sayısı olmayan (None) satır, sıralamada sona gider ve sıra hesabına girmez.
- `Sen` satırı vurgulu; vurgu yalnızca renkle değil, işaret + kalın yazıyla
  (DESIGN.md: anlam renkle tek başına taşınmaz).
- Sayılar tabular rakamla, sağa hizalı.
- Giriş noktaları: panodaki "Yayınlarım" kartında "Takip ettiklerinle kıyasla"
  bağlantısı; yazarlar sekmesinde aynı bağlantı.

### Boş ve hata durumları

| Durum | Gösterilen |
|-------|------------|
| Doğrulanmış ORCID yok | Açıklama + kimlikler sekmesine bağlantı; tablo yok |
| ORCID OpenAlex'te çözülemiyor | "Profilin OpenAlex'te bulunamadı"; tablo yok |
| OpenAlex kaynağı kapalı | "OpenAlex kapalı olduğu için kıyas yapılamıyor" |
| Takip edilen yazar yok | `Sen` satırı tek başına + "Yazar takip et" bağlantısı |
| OpenAlex hata / kısıt, önbellek boş | Satırlar durur, sayılar "—", üstte "Sayılar şu an alınamadı" |
| Kısmi (bazıları önbellekte) | Olanlar gösterilir, eksikler "—"; sıra yalnız sayısı olanlarla |

### Admin kontrolü

- Sistem ayarı `researcher_compare_enabled`, **varsayılan açık**, modül
  tarafından `toggle_registry.register_system_toggle` ile kaydedilir
  (`scrape/views/settings_tabs.py`'deki kaynak anahtarlarıyla aynı yol).
  Çekirdeğe modüle özel alan **eklenmez** (`max_user_channels` emsali
  izlenmez; kural 1).
- **Çekirdek değişikliği (benim kararım):** `SystemToggle`'a ve
  `register_system_toggle`'a `default: bool = False` eklenir;
  `core/settings/routes.py` formu `get_system_setting(key, toggle.default)`
  ile doldurur. Bugünkü anahtarlar `False` ile kalır (ölçülü / lisanslı
  kaynaklar için "hiç ayarlanmadı = kapalı" kuralı değişmez). Neden:
  aksi hâlde yeni kurulumda kutu boş görünür ve admin sayfayı başka bir sebeple
  kaydettiği ilk anda özellik sessizce kapanır.
- Kapalıyken: sayfa ve parça rotaları 404, bağlantılar gizli.
- Okuma her istekte, `get_system_setting("researcher_compare_enabled", True)`;
  bozuk değer → varsayılan.

### Kurallar

- Yeni string'ler Babel API ile tek tek (TR + EN kimlik).
- `docs/SCRAPING.md §15`'e kısa bir "Araştırmacı kıyası" alt bölümü;
  `CLAUDE.md`'ye bir satır gerekmez (yeni tuzak yok) — varsa ekle.
- Migration yok.

## Builder'a kalanlar

- Rota adları ve URL'ler (`scrape` blueprint'i altında, `views/` kalıbıyla).
- Şablonun tam düzeni, DESIGN.md sınırları içinde.
- Test dağılımı; adaptör testleri modülün kendi `requests`/`_session`'ını yamalar.
