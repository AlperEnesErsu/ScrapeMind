# Tasarım sistemi

Bu sayfa `app/core/static/css/theme.css`'in **neden** öyle olduğunu anlatır. Ne
olduğunu dosyanın kendisi zaten söylüyor; buradaki şey, oraya bakınca
anlaşılmayan kararlar ve onları koruyan denetimler.

## İşaret

Elle yazılan tek kopya `app/core/static/img/logo.svg`. Geri kalan üçü ondan
türetilir:

```bash
venv/Scripts/python.exe scripts/render_favicon.py
```

Bu komut `core/_logo.html` (topbar'a inline giren Jinja partial'ı),
`favicon.svg` (marka rengi gömülü) ve iki PNG üretir. **İşareti değiştirdiysen
bu komutu çalıştır** — dördü elle tutulsaydı ilk oynatmada birbirlerinden
kopardı.

Partial'ın inline olması zorunlu: `<img>` ile yüklenen SVG kendi belgesidir ve
sayfanın `currentColor`'ını göremez, dolayısıyla işaret siyah çıkar.

## Palet

Nar kabuğundan türer. `--brand-*` marka, `--neutral-*` ona doğru eğik gri,
dördüncü aile semantik roller.

Metin olarak kullanılan her adım `--neutral-50` zemininde WCAG AA'yı geçer ve
ölçülen oran token'ın yanındaki yorumda yazar. **O yorumlar süs değil** —
`test_documented_contrast_ratios_are_true` onları yeniden hesaplayıp
karşılaştırır, yani yanlış bir yorum testi düşürür.

### Kırmızı marka / kırmızı tehlike

Marka kırmızı, tehlike de kırmızı; aralarında 17° var. Bu, "Kaydet" ile "Sil"i
bir bakışta ayırmaya yetmiyor. AA'yı geçip 38°'deki `--warning` amberine de
çarpmayan daha kırmızı bir tehlike rengi arandı — o dilimin tamamı tarandı,
sadece kahverengiler döndü. Yani **renk bu sorunu çözemiyor.**

Çözüm forma bağlı:

- Birincil eylem **dolu** garnet buton.
- Yıkıcı eylem **outline** kırmızı, asla dolu değil.
- İkincil eylem **nötr** outline — garnet outline, kırmızı outline'la yarışıp
  yıkıcı olanı gizlediği için bilerek markasız.
- Dolu bir primary ile dolu bir danger yan yana durmaz.

`test_brand_and_danger_stay_separable_by_form_not_hue` bu varyantların
kalktığını fark eder.

Şablonda kullanılan **her** `btn-outline-*` varyantı `theme.css`'te yeniden
tanımlı olmalı: buton renkleri bileşen değişkenlerinden okunur, `.text-*`
eşlemesi onlara ulaşmaz. `btn-outline-info` uzun süre Bootstrap'ın camgöbeği
rengiyle (#0dcaf0, zeminde 1.9:1) kaldı — makale detayının not filtresinde,
koleksiyon paylaş butonunda ve "Senin için"de. Artık `--info`'ya bağlı ve
`test_every_outline_variant_in_use_is_repointed` tanımsız bir varyantı yakalar.

## Tipografi

IBM Plex Sans (arayüz) + IBM Plex Mono (DOI, crontab, görev adı). Plex teknik
dokümantasyon için çizildi ve Türkçenin ihtiyaç duyduğu Latin Extended setini
tam taşıyor.

Dokuz adımlık ölçek: `--text-2xs` (11px) … `--text-3xl` (32px). **11px taban** —
altındaki her değer karar değil, birikmiş bir kazaydı.

İkon boyutları ayrı (`--icon-dot`, `--icon-xl`): boş durum çizimi ve durum
noktası metin değil, onları okuma ölçeğine sokmak 7px ve 36px literallerini
üreten hatanın kendisiydi.

`font-size: <sayı>` yazma — ne CSS'te ne şablonda. İki test bunu tutuyor. Tek
istisna bildirimi rozetindeki `0.5em`, ki o bilerek ebeveynine göreli.

## Kategorik renkler

Altı ton artı bir nötr: `--cat-{blue,teal,green,orange,indigo,magenta,slate}`,
her biri `-tint` (zemin) ve `-ink` (metin) çiftiyle.

Tonlar göz kararı değil: normal görüş **ve** simüle edilmiş döteranopi ile
protanopi altında en küçük çift mesafesi maksimize edilerek seçildi. En kötü
çift 41 birim. Altıda durmasının sebebi, dokuzda hiçbir dizilimin ayrılabilir
kalmaması. Her ton markadan en az 30° uzak, ki bir kaynak rozeti marka kromu
gibi okunmasın.

**14 kaynak, 7 renk.** Renk on dört ayrımı taşıyamaz ve rozet zaten kaynak adını
yazıyor. Aileye göre gruplanmış — turuncu "patent" demek. Yeni bir kaynak
eklerken `theme.css`'te ona bir aile ver; kural yoksa rozet stilsiz çıkar ve bu
sessizce olur (altı kaynak uzun süre böyle kaldı).

### Quartile sıralıdır, kategorik değil

Q1–Q4 bir sıralama, o yüzden tek tonda **sıralı rampa**: doygunluk düşer,
parlaklık artar. Tint parlaklığının monoton artması, sıranın gri tonda ve renk
körlüğünde hayatta kalmasını sağlayan şey.
`test_quartile_ramp_stays_ordinal` bunu ölçer.

## Telefon ve tablet

Üç cihaz sınıfı, üç karar (Aralık 2026). Kurallar `theme.css`'in sonundaki
"Phone and tablet" bölümünde.

- **Gezinme.** Telefonda (<768px) üst bar **tek satır**: hamburger · işaret ·
  arama · bildirim · kullanıcı. Dil seçici md altında kullanıcı menüsüne taşınır;
  360px altında marka adı, 576px altında kullanıcı adı yalnızca görsel olarak
  gizlenir (ekran okuyucu ikisini de okur). Tablette (768–991px) sol menü
  **ikon şerididir** (64px); `«` düğmesi onu tam genişliğe açar (`.expanded`,
  hatırlanmaz). Masaüstündeki kalıcı daraltma (`.collapsed`) md altında
  uygulanmaz. Şeritte etiketler `display:none` değil kırpılarak gizlenir —
  bağlantının tek adı onlar.
- **Tablolar.** lg altında `.table-responsive` içindeki tablo hücreleri
  kırılmaz, tablo kendi kabında yana kayar; ilk sütun sabit kalır, sağ kenardaki
  gölge devamı olduğunu söyler. Önemsiz sütunlar (`Kullanıcı ID`, `IP`) dar
  ekranda `d-none d-*-table-cell` ile düşer. Kırılması gereken hücre
  `.text-wrap` ile geri döner. `.table-responsive` **konumlandırılmış** olmalı:
  satır içi formların `visually-hidden` etiketleri `position:absolute` ve
  kaydırma kabını kırpmadan aşıp sayfayı 280px'te 98px genişletiyordu.
- **Formlar.** Uzun filtre formları md altında "Filtreler" düğmesinin arkasına
  katlanır ve düğme **kaç filtrenin dolu olduğunu** gösterir — katlanmış filtre
  gizli filtre olmasın. Birincil alan (kütüphane aramasında metin) katlanmaz.
  Ayar sekmeleri lg altında yana kayan tek satırlık hap şerididir; aktif sekme
  yüklemede görünür konuma kaydırılır.

Dokunmatik ekranda (`hover: none` + `pointer: coarse`) klavye kısayolu ipucu
gösterilmez.

## Denetimler

### Otomatik (her koşuda)

`tests/core/test_design_system.py` — 8 test, tarayıcı gerektirmez, CI'da
kendiliğinden çalışır. Renk çifti kontrolü artık **dosyada tanımlı her**
`-tint`/`-ink` ve `X`/`X-bg` çiftini denetliyor, akılda kalan iki aileyi değil:
`--paper-note` tam olarak o yüzden 3.71:1'de gözden kaçmıştı. Her biri bu repoda **en az bir kez gerçekleşmiş** bir
bozulmayı yakalar. Hepsi mutasyonla doğrulandı: kuralı bozunca gerçekten
düşüyorlar.

### Tarayıcı denetimi (CI'da, ayrı iş olarak)

`ui-audit` işi otuz bir sayfayı basıp axe-core (WCAG 2.2 A/AA) ve 280/320/414px
reflow kontrolünden geçirir: panel, keşfet (dolu, filtreli-boş ve gizlenenler), kütüphane, kütüphane araması, canlı
arama, görevler, kullanıcılar, roller, menü öğeleri, denetim kaydı, profil, dört
çalışma alanı sekmesi, raporlar, öğrenme haritası raporu, patent araştırması,
Patent Takibi ve yükleme paneli, ve makale detayı — detayın **beş modunun her biri** (özgün, Türkçe, AI
analizi, makaleye sor, atıf grafiği) dolu hâliyle, ayrıca henüz üretilmemiş
(AI analizi, makaleye sor) ve model yapılandırılmamış (AI analizi, makaleye sor)
durumlarıyla. Yerelde de aynısını koşabilirsin:

```bash
npm ci && npx playwright install chromium
venv/Scripts/python.exe scripts/render_pages.py ui-audit-pages
node scripts/audit_ui.mjs ui-audit-pages
```

Sayfalar Flask'ın test client'ıyla basılıyor, giriş formu sürülerek değil —
böylece denetim, giriş formunun çalışmasına bağlı olmuyor. Statik `/static/`
bağlantıları göreli yola çevriliyor, yani gerçek stylesheet yüklü hâlde
denetleniyor.

`pytest` bu sınıfı göremez: bu uygulamanın **her sayfası** aylarca 320px'te
yana kaydı ve altı sayfada ekran okuyucunun isimsiz okuduğu kontroller vardı,
suite bunların hiçbirinde kırmızıya dönmedi.

Denetim yalnızca **basılan durumu** görür. Görülmüş makale kartı `opacity: 0.78`
ile soluklaştırılıyordu; saydamlık karttaki her rengi zemine karıştırdığı için
ikincil metin 3.71:1'e, kaynak rozeti 4.48:1'e düştü. Örnek makale hiç açılmadığı
için CI o durumu hiç basmadı; `render_pages.py` artık görülmüş bir kart da üretiyor.
İki kural çıkıyor:

- **Bir durumu saydamlıkla soluklaştırma.** Geri plana itmek için zemin ya da ağırlık
  değiştir (görülmüş kart `--paper-card-bg`'yi `--neutral-50`'ye çeker), metin
  renklerini değil.
- **Yeni bir kart durumu eklerken örnek veriye de ekle** — denetimin göremediği durum
  denetlenmemiş durumdur.

Makale detayı bunun ikinci örneği: yalnızca varsayılan modu denetleniyordu ve
"Makaleye sor" formunun gönder düğmesi, adı olmayan bir ikon olarak (ekran okuyucu
yalnızca "düğme" der) bu yüzden hayatta kaldı. AI modları bir model bir kez yanıt
verene kadar kendi içeriklerini göstermez; `render_pages.py` hiçbir model çağırmaz,
modelin bırakacağı satırları (çeviri, analiz, iki sohbet mesajı) doğrudan yazar ve
"model yapılandırılmış" durumunu yer tutucu bir anahtarla basar. Atıf grafiği
verisini sayfa yüklendikten sonra kendi uç noktasından çeker; `file://` altında bu
adres boşa düşeceği için uç nokta test client'ıyla çağrılır (yalnızca ağ yarısı —
OpenAlex — fikstürle değiştirilir) ve yanıt `data:` URL olarak sayfaya gömülür.
Denetim, grafik yüklenip spinner kalkana kadar bekler. Bir düğüme tıklayınca açılan
ayrıntı kartı hâlâ denetim dışında: tıklama gerektiren her durum gibi.

Taşma bulgusundaki "widest" ipucu yalnızca **görünen** sağ kenarı sayar: kırpılmış
öğeler (`.visually-hidden`, KaTeX'in MathML kopyası) ve kaydırılan/kırpan bir kabın
içinde kalan kısım elenir. Eskiden 1px'e kırpılmış MathML'i suçlu diye gösteriyordu.
Geçti/kaldı kararı bundan etkilenmez.

### Bilinen muafiyet

Kütüphane sayfasındaki aktivite ısı haritasının hücreleri 10px, WCAG 2.2'nin
istediği 24px dokunma hedefinin altında — ve bir yıl görünümü 24px'te
çizilemez. Standart bunun yerine **eşdeğer kontrol** koymaya izin veriyor; ısı
haritasının yanındaki tarih girdisi aynı filtreyi sürüyor ve klavyeyle
erişilebilir.

Bu muafiyet `scripts/audit_ui.mjs` içinde **dar kapsamlı** olarak tanımlı: bu
kural, bu öğeler, bu sayfa. Başka bir sayfada ya da başka öğelerde çıkan bir
`target-size` bulgusu gerçektir ve denetimi kırar.

**Bu, bilerek kabul edilmiş tek ihlal.**
