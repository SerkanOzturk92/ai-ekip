# ai-ekip

Kendi AI aboneliklerinle çok modelli bir ajan ekibi kuran yerel orkestratör.

İşi sen verirsin. **Lider ajan** işi alt görevlere böler ve her alt görev için en
uygun modeli seçer. Örneğin analizi Gemini yapar, kodu Claude Opus yazar. Seçilen
aboneliğin resmi CLI'ı arka planda kendiliğinden başlatılır. Bağımsız görevler
paralel çalışır. Ajanlar ortak memo ve ortak skilleri kullanır. Sonunda lider
çıktıları birleştirip tek bir rapor yazar.

```
Sen: "Bu projeyi incele, sorunları bul, öncelik listesi çıkar"
  │
  ▼
Lider (Claude Opus) → plan + model seçimi → sen onaylarsın
  │
  ├─ analiz   → Gemini 4 (Antigravity)   ┐ paralel
  ├─ hatalar  → Claude Opus (Claude Code) ┘
  └─ öncelik  → Claude Sonnet  (ikisine bağımlı)
  │
  ▼
Lider birleştirir → rapor.md
```

## Nasıl bağlanır? Resmi CLI'larla

| Abonelik | CLI | Durum |
|---|---|---|
| Claude Pro/Max | `claude` (Claude Code) | ✅ çalışıyor |
| Google AI / Antigravity | `agy` (Antigravity CLI): Gemini 4 ve Antigravity kotasındaki Claude modelleri | ✅ çalışıyor, kalan kota da okunuyor |
| ChatGPT | `codex` | ⏳ adaptör yazıldı, CLI kurulu olmadığı için test edilmedi |
| Gemini CLI (`gemini`) | — | ❌ kişisel Google girişi artık desteklenmiyor, Antigravity kullanılıyor |

Uygulama hiçbir oturum bilgisine (cookie, token) dokunmaz. Her CLI'a **bir kez**
kendin giriş yaparsın, gerisini araç yapar.

## Kurulum

```bash
git clone https://github.com/SerkanOzturk92/ai-ekip
cd ai-ekip
pip install -e ".[dev]"
ai-ekip doktor --test      # hangi abonelikler bağlı, giriş tamam mı, kota ne durumda
```

## Kullanım

```bash
ai-ekip calistir "Bu projeyi incele ve iyileştirme raporu hazırla" --proje F:\\projem
ai-ekip calistir "..." --sadece-plan    # sadece planı ve model seçimlerini göster
ai-ekip calistir "..." --evet           # planı sormadan başlat
ai-ekip gecmis                          # geçmiş çalışmalar
ai-ekip gecmis <id> --olaylar           # hangi görev hangi modelde, neden, kaç sn
ai-ekip memo liste                      # ajanların yazdığı taslak notlar
ai-ekip memo onayla 3 4                 # notları kalıcı ortak hafızaya al
ai-ekip memo ekle "Proje Godot 4.7 kullanıyor"
ai-ekip skiller                         # ortak skiller
```

Çalışmanın plan, çıktılar ve rapor dosyaları `~/.ai-ekip/calismalar/<id>/`
altında tutulur. Veritabanı `~/.ai-ekip/ekip.db` dosyasıdır (SQLite, WAL).
Veri klasörünü `AI_EKIP_HOME` ortam değişkeniyle değiştirebilirsin.

## Ekibi ayarlamak

`ai_ekip/varsayilan_ekip.toml` dosyasını `ekip.local.toml` (çalıştığın klasörde)
ya da `~/.ai-ekip/ekip.toml` olarak kopyalayıp düzenle:

- **İşçi** = abonelik (adaptör) + model + güçlü yanlar (`kod`, `mimari`, `analiz`,
  `arastirma`, `yazim`, `inceleme`, `uzun_baglam`; 0..1 arası ağırlık).
- **Lider** ve yedekleri: planlama ve birleştirme için kullanılır.
- **Sınırlar**: en fazla görev sayısı, paralel ajan sayısı, zaman aşımı, en düşük
  kota yüzdesi, görev başına deneme sayısı.

## Model seçimi nasıl yapılıyor?

1. Lider her görev için bir yetenek ve bir işçi önerir, nedenini de yazar.
2. Yönlendirici önerinin uygulanıp uygulanamayacağını kontrol eder: CLI kurulu
   mu, adaptör destekleniyor mu, kota yeterli mi. Uygun değilse o yetenekte en
   yüksek puanlı işçiyi seçer.
3. Bir ajan hata verirse görev sıradaki işçiye geçer. Limiti dolan işçi o
   çalışma boyunca seçimden çıkarılır.
4. Her seçim ve nedeni olay kaydına yazılır (`ai-ekip gecmis <id> --olaylar`).

Kota bilgisi sadece CLI gerçekten bildiriyorsa kullanılır (şu an `agy usage`).
Bilinmeyen kota "bilinmiyor" olarak kalır, asla tahmin edilmez.

## Ortak hafıza ve skiller

- Ajanlar kalıcı bulgularını çıktılarının sonundaki `## MEMO` bölümüne yazar.
  Bunlar **taslak** olarak kaydedilir ve aynı çalışmadaki sonraki ajanlara
  "doğrulanmamış" etiketiyle gösterilir. Kalıcı ortak hafızaya ancak sen
  onaylayınca (`memo onayla`) geçer.
- Skiller Agent Skills formatındaki `SKILL.md` klasörleridir. Varsayılan olarak
  `~/.claude/skills` ve `~/.ai-ekip/skills` okunur. Lider göreve uygun skilleri
  seçer, skill içeriği o ajanın talimatına eklenir. Bu yüzden skill hangi
  modelde çalışırsa çalışsın aynı şekilde kullanılır.

## Güvenlik (şu anki sürüm)

- Ajanlar **salt okunur** çalışır. Claude'da sadece `Read`, `Glob` ve `Grep`
  araçları açıktır, Antigravity `plan` modunda çalışır. Dosya değiştiremez,
  komut çalıştıramazlar.
- Plan çalışmadan önce sana gösterilir ve onayın istenir.
- `Ctrl+C` tüm ajanları durdurur ve çalışma `iptal` olarak kaydedilir.

Yazma yetkisi (git worktree izolasyonu ve işlem bazlı onay ile) yol
haritasındadır, bkz. [PLAN.md](PLAN.md).

## Testler

```bash
pytest
```

Testler gerçek CLI çağırmaz, sahte adaptörlerle çalışır.

## Lisans

MIT
