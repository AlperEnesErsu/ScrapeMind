# ORCID doğrulama — tasarım

Tarih: 10 Aralık 2026 · Durum: onaylandı · Plan: `docs/superpowers/plans/2026-12-10-orcid-verification.md`

## Niyet ve neden

Bir kullanıcının profilinde gösterdiği ORCID'in gerçekten ona ait olduğu
**kanıtlanmış** olmalı. Bugün ORCID doğrulamasız kaydediliyor: herkes
herkesin ORCID'ini ekleyebiliyor, tek etkisi Yazarlar sekmesindeki "kendi
yayınlarını takip et" önerisi. Panel her zaman "0 doğrulanmış kimlik" diyor,
çünkü ORCID için bir doğrulama akışı yok.

Bu iş iki şey için temel:

- kullanıcının hesabının ilk kez gerçek bir değer üretmesi (kendi araştırmacı
  görünümü), ve
- park edilen kurum panosu / araştırmacı kıyası fikri. Kıyaslanan kişinin
  gerçekten o kişi olduğu bilinmeden kıyas anlamsız ve manipülasyona açık.

## Hedefler

1. **Sahiplik kesinleşir.** Bir ORCID'i yalnızca ORCID hesabına giriş
   yapabilen kişi doğrulayabilir. Doğrulama, aynı ORCID'i başka bir hesapta
   doğrulamasız tutan kaydı düşürür. Doğrulamasız bir ORCID başkasını
   engelleyemez.
2. **Kendi araştırmacı görünümü.** Doğrulanınca ORCID, OpenAlex yazar
   kaydına çözülür; kimlikler sekmesinde ve panelde "Yayınlarım" görünür:
   yayın sayısı, toplam atıf, yayınlara bağlantı.
3. **Kıyas kuralı.** "Yalnızca doğrulanmış ORCID sayılır" kuralı kodda tek bir
   yardımcıyla tanımlanır; ileride yazılacak her sıralama / karşılaştırma onu
   kullanır.

## Hedef olmayanlar

- ORCID ile **giriş** yapma (login stratejisi). Hesaba kimlik *bağlamak*
  yeterli.
- ORCID kaydına **yazma** (yayın ekleme vb.). Ücretli Member API ister.
- "Makalen atıf aldı" bildirimi — değerli ama ayrı iş, ikinci adım.
- Kendi konularından ilgi alanı önerisi — sonra.
- Kurum panosunun kendisi — park edildi; burada yalnızca kuralı kuruyoruz.

## Anti-hedefler (çalışsa bile başarısızlık sayılır)

- ORCID access token'ını saklamak. Token 20 yıl geçerli ve hiçbir işimize
  yaramıyor; sızarsa kullanıcının ORCID kaydını okuma yetkisi verir.
- iD'yi tarayıcıdan gelen bir parametreden almak. iD yalnızca sunucunun
  ORCID token uç noktasından aldığı yanıttan gelir.
- Anahtar tanımlı değilken kimlikler sekmesini bozmak. Akış yoksa sayfa
  bugünkü gibi çalışmalı.

## Kısıtlar

- `app/core/` `app/modules/`'dan import etmez. ORCID akademik bir kimlik;
  kod `app/modules/academic/` altında. Core'daki `oauth_base` *giriş* için;
  kalıp olarak bakılır, doğrudan kullanılmaz.
- Repo herkese açık: istemci bilgileri `.env`'de, `.env.example`'da boş yer
  tutucu.
- ORCID canlı ortamda yalnızca **HTTPS** yönlendirme adresi kabul ediyor;
  domain tam eşleşmeli. Yerel geliştirme **sandbox** ile
  (`sandbox.orcid.org`, ayrı ve ücretsiz istemci).
- `UserIdentifier` üzerindeki `uq_id_type_value` (değer tüm sistemde tek
  kullanıcıya ait) **korunur** — migration gerekmez. Ele geçirme sorunu
  kısıtı gevşeterek değil, doğrulamanın doğrulamasız kaydı düşürmesiyle
  çözülür.
- Yeni çeviri metinleri Babel API ile eklenir, `pybabel update` kullanılmaz.

## Yaklaşımlar

| Yaklaşım | Artı | Eksi | Karar |
|---|---|---|---|
| **A. ORCID OAuth (OpenID, `openid` kapsamı)** | Tek sağlam sahiplik kanıtı; iD sunucudan sunucuya gelir; ücretsiz Public API istemcisi yeter | İstemci kaydı gerekir; canlıda HTTPS | **Seçildi** |
| B. Profile kod yazdırma (public kayıttan okuma) | Anahtar gerekmez | Kullanıcı için zahmetli; ORCID arayüzüne/alanına bağımlı, kırılgan | Elendi |
| C. E-posta eşleştirme | Ek kayıt yok | ORCID e-postaları çoğunlukla gizli; zayıf kanıt | Elendi |
| D. Admin / kurum onayı | Kurum fikrine yakın | Ölçeklenmez, kanıt değil beyan | Elendi (ileride kurum panosunda ek katman olabilir) |

Seçim: A. Kullanıcı yöntemi geliştiriciye bıraktı; gerekçe yukarıda.

## Tasarım

### Yapılandırma

```
ORCID_CLIENT_ID=
ORCID_CLIENT_SECRET=
ORCID_BASE_URL=https://orcid.org      # yerelde https://sandbox.orcid.org
```

`os.getenv` ile okunur (diğer kaynak anahtarları gibi). İkisi de boşsa akış
**kapalıdır**: "ORCID ile bağla" düğmesi görünmez, elle ekleme bugünkü gibi
doğrulamasız çalışır ve satırda "doğrulanmadı" yazar.

### Akış

1. Kimlikler sekmesinde **"ORCID ile bağla"** düğmesi →
   `GET /profile/identifiers/orcid/connect`.
2. Sunucu rastgele bir `state` üretir, oturuma yazar, kullanıcıyı
   `{ORCID_BASE_URL}/oauth/authorize?client_id=…&response_type=code&scope=openid&redirect_uri=…&state=…`
   adresine yönlendirir. `redirect_uri` = `url_for(..., _external=True)`.
3. ORCID → `GET /profile/identifiers/orcid/callback?code=…&state=…`.
4. Sunucu `state`'i oturumdakiyle karşılaştırır (eşleşmezse reddeder, tek
   kullanımlık — oturumdan silinir), sonra `POST {ORCID_BASE_URL}/oauth/token`
   (`grant_type=authorization_code`, `code`, `redirect_uri`, istemci bilgileri;
   zaman aşımı var). Yanıttaki `orcid` alanı iD'dir; `name` görüntü için.
   Token'lar saklanmaz.
5. `verify_orcid(user, orcid_id)` (service):
   - Bu kullanıcıda bu iD zaten doğrulanmışsa: değişiklik yok, "zaten
     doğrulanmış".
   - **Başka** bir kullanıcıda bu iD **doğrulanmış** ise: reddet — "bu ORCID
     başka bir hesapta doğrulanmış". (Aynı kişinin iki hesabı; birleştirme bu
     işin kapsamı dışında.)
   - Başka bir kullanıcıda **doğrulamasız** ise: o satır silinir, audit
     kaydı düşülür (`user.identifier_evicted`), o kullanıcıya bildirim gider
     ("ORCID'iniz sahibi tarafından doğrulandı ve hesabınızdan kaldırıldı").
   - Bu kullanıcıda doğrulamasız varsa: doğrulanmış yapılır. Yoksa doğrulanmış
     olarak eklenir.
   - Audit: `user.identifier_verified` (`method=orcid_oauth`).
6. Doğrulanınca OpenAlex yazar kaydı `openalex_source.fetch_author(orcid)` ile
   çözülür. Başarısızlık doğrulamayı **engellemez** — yalnızca "Yayınlarım"
   boş kalır ve bir sonraki görüntülemede yeniden denenir.

### Elle ekleme

- ORCID elle eklenebilmeye devam eder (akış kapalıyken tek yol). Doğrulamasız
  eklenir.
- Değer başka hesapta **doğrulamasız** duruyorsa bugün "already registered"
  hatası veriliyor. Akış açıksa hata metni "ORCID ile bağla" düğmesini
  önerir: doğrulama eski kaydı düşürecektir.

### Kendi araştırmacı görünümü

- OpenAlex yazar kimliği bir yerde saklanır ki her görüntülemede ORCID'i
  yeniden çözmeyelim. Öneri: `UserIdentifier`'a migration'sız bir yer yok;
  bu yüzden **yeni nullable kolon** `openalex_author_id` (String(32)) —
  tek, küçük migration. (Alternatif: hiç saklamamak, her seferinde çözmek —
  OpenAlex bütçesini yer.)
- Kimlikler sekmesinde doğrulanmış ORCID satırında: "Doğrulandı" rozeti,
  yayın sayısı, toplam atıf, "Yayınlarım" bağlantısı →
  `scrape.live_author` (#159'daki yazar sayfası).
- Panelde, doğrulanmış ORCID varsa küçük bir "Araştırmacı profilim" kartı
  (aynı üç bilgi). Sayılar canlı OpenAlex'ten, kısa süreli önbellekle; hata
  olursa kart sayısız, yalnızca bağlantıyla görünür.
- Yazarlar sekmesindeki "kendi yayınlarını takip et" önerisi yalnızca
  **doğrulanmış** ORCID'leri listeler.

### Kıyas kuralı

`academic.service.verified_orcid(user) -> str | None` ve
`verified_orcid_users(query)` gibi tek bir yardımcı. Bugün yalnızca panel
sayacı ve yazar önerisi kullanır; kurum panosu yazıldığında yalnızca bunu
kullanacak. `docs/` içinde kısa bir not: "doğrulanmamış profil hiçbir
sıralamaya girmez".

### Güvenlik

- `state`: oturuma bağlı, tek kullanımlık, sabit-zamanlı karşılaştırma.
- iD yalnızca token yanıtından; biçimi `normalize_orcid` ile doğrulanır.
- Token uç noktasına giden istek sabit `ORCID_BASE_URL`'e gider; kullanıcı
  girdisi URL'ye girmez (SSRF yüzeyi yok).
- Hata durumları (kullanıcı ORCID'de "Reddet" dedi → `error=access_denied`,
  ağ hatası, geçersiz state) ham hata göstermez; kimlikler sekmesine açıklayıcı
  bir flash ile döner.
- Audit: doğrulama, düşürme ve reddedilen deneme kaydedilir.

## Testler

- Token uç noktası monkeypatch'lenir; gerçek ORCID'e istek gitmez.
- Kapsam: başarılı doğrulama (yeni / mevcut doğrulamasız), başka hesaptaki
  doğrulamasızı düşürme + bildirim + audit, başka hesapta doğrulanmışsa ret,
  state uyuşmazlığı, `access_denied`, token ağ hatası, yapılandırma yokken
  düğmenin gizlenmesi ve rotanın 404 vermesi, OpenAlex çözümü başarısızken
  doğrulamanın yine de tamamlanması, panel sayacı.
- Elle doğrulama: sandbox istemcisiyle yerelde bir kez uçtan uca.

## Geliştiricinin verdiği kararlar (kullanıcı kontrol etsin)

- Başka hesapta doğrulanmış ORCID → reddedilir, hesap birleştirme yok.
- Başka hesaptaki doğrulamasız kayıt **sessizce değil**, bildirimle ve audit
  kaydıyla düşürülür. Bildirim alıcının dilinde yazılır
  (`force_locale(recipient_locale(evicted_user))`).
- OpenAlex yazar kimliği `user_identifiers.openalex_author_id` kolonunda
  saklanır (tek migration; eklemeden hemen önce `origin/main` head'ine bak).
- OpenAlex bu dağıtımda kapalıysa "Yayınlarım" bölümü ve panel kartı hiç
  görünmez; doğrulama yine çalışır.
- Doğrulanmış ORCID silinebilir (normal silme); yeniden bağlamak yeni bir
  ORCID girişi ister.

## Geliştiriciye kalanlar

- Panel kartının tam yerleşimi (DESIGN.md kurallarıyla).
- OpenAlex sayılarının önbellek süresi (öneri: 24 saat, Redis yoksa
  önbelleksiz).
- Bildirim metinleri (TR/EN).

## Kullanıcıdan gereken

- ORCID Public API istemcisi: önce **sandbox** (yerel deneme), sonra canlı.
  Canlı istemcinin yönlendirme adresi canlı domain + HTTPS olmalı.
