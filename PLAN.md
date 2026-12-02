# Yol haritası

Hedef: kullanıcının sahip olduğu AI aboneliklerini (resmi CLI'lar) ve API
anahtarlarını tek bir ekipte toplayan, lider ajanın iş başına model seçtiği,
ajanların ortak memo ve skillerle birlikte çalıştığı yerel bir araç.

İlkeler:
- Resmi CLI/SDK dışında hiçbir kimlik doğrulama yolu kullanılmaz.
- Kota ve kullanım verisi uydurulmaz; bilinmiyorsa "bilinmiyor" yazılır.
- Her aşama küçük ve doğrulanabilir olur; doğrulanmayan özellik "bitti" sayılmaz.

## Faz 0 — Kavram kanıtı ✅ (v0.1)

- [x] `claude -p` ve `agy -p` başsız çalıştırma, JSON çıktı, yapılandırılmış plan
- [x] Kurulu CLI'ları bulma, giriş testi, `agy usage` ile gerçek kota okuma
- [x] Lider: plan (JSON şema) → doğrulama (döngü, eksik bağımlılık, sınırlar) → bir kez düzeltme
- [x] Yönlendirici: yetenek puanı, liderin tercihi, kota eşiği, yedek işçi, limit dolunca dışlama
- [x] Zamanlayıcı: bağımsız görevler paralel, bağımlılar sıralı, başarısız bağımlılıkta atlama
- [x] Ortak memo (taslak → onaylı), ortak skiller (SKILL.md), SQLite kalıcılık, olay kaydı
- [x] Lider birleştirmesi → `rapor.md`; durum: tamamlandi / kismen / basarisiz / iptal
- [x] CLI: `doktor`, `calistir`, `gecmis`, `memo`, `skiller`; sahte adaptörlü test paketi

## Faz 1 — Sağlamlaştırma

- [ ] Yarıda kalan çalışmayı devam ettirme (`ai-ekip devam <id>`): tamamlanan görevleri yeniden çalıştırma
- [ ] Canlı akış: `stream-json` ile ajanların ara adımlarını (araç çağrıları) olay olarak kaydetme
- [ ] Ortak memo için yerel MCP sunucusu: ajanlar çalışırken `memo_oku` / `memo_yaz` çağırabilsin
- [ ] Codex adaptörü (CLI kurulup test edildikten sonra) ve API anahtarlı adaptörler (Anthropic / Gemini API)
- [ ] Çalışma başına süre ve harcama bütçesi (CLI'ın bildirdiği maliyet varsa)
- [ ] Yönlendirmede geçmiş başarı: hangi işçi hangi yetenekte kaç kez başarılı/başarısız oldu

## Faz 2 — Yazma yetkisi (kontrollü)

- [ ] Kod yazan her ajan kendi git worktree'sinde çalışır; ana çalışma alanına dokunmaz
- [ ] İşlem bazlı onay: dosya yazma, komut, paket kurma, commit/push için onay kuyruğu
- [ ] Onay, işlemin içeriğine (hash) bağlı olur; içerik değişirse yeniden onay istenir
- [ ] Lider değişiklikleri birleştirir, testleri çalıştırır, farkı (diff) sana sunar

## Faz 3 — Arayüz

- [ ] Yerel web paneli (daemon + WebSocket): canlı ajan akışı, model seçimleri, onay merkezi, geçmiş, memo onayı
- [ ] Ekip ve işçi düzenleme ekranları

## Faz 4 — Ekipler ve ürünleşme

- [ ] Ekip şablonları: Yazılım, Oyun geliştirme, YouTube üretim, Araştırma
- [ ] model-router entegrasyonu (içerik iş akışları: transkript, Shorts, kurgu planı)
- [ ] Masaüstü paketi (Tauri) ve kurulum
- [ ] Ürünleşmeden önce: her sağlayıcının CLI otomasyonu için kullanım koşullarının kontrolü

## Bilinen sınırlamalar (v0.1)

- Ajanlar salt okunur; çıktı sadece metin/rapor.
- Antigravity'de çok uzun talimatlar geçici bir dosyaya yazılıp ajandan okuması isteniyor (komut satırı sınırı).
- Claude Code başsız modda kalan kotayı bildirmiyor: kota "bilinmiyor".
- Çökme sonrası çalışma `calisiyor` durumunda kalır; otomatik devam yok (Faz 1).
- Gemini CLI kişisel girişle artık çalışmıyor; Gemini, Antigravity üzerinden kullanılıyor.
