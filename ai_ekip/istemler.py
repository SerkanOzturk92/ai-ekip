"""Lider ve ajan istemleri (prompt metinleri)."""
from __future__ import annotations

import json
from pathlib import Path

from .ayar import YETENEKLER, Sinirlar
from .gorev_grafigi import Gorev, Plan
from .skiller import Skill
from .yonlendirici import Yonlendirici

MAX_BAGIMLILIK_KARAKTER = 12_000


def _kes(metin: str, sinir: int, yol: Path | None = None) -> str:
    if len(metin) <= sinir:
        return metin
    ek = f" Tamamı: {yol}" if yol else ""
    return metin[:sinir] + f"\n\n[... {len(metin) - sinir} karakter kısaltıldı.{ek}]"


def _memo_metni(onayli: list[str], taslak: list[str]) -> str:
    parca = []
    if onayli:
        parca.append("Onaylı ortak bilgiler (güvenilir):\n" + "\n".join(f"- {m}" for m in onayli))
    if taslak:
        parca.append(
            "Bu çalışmada diğer ajanların yazdığı taslak notlar (doğrulanmadı, dikkatle kullan):\n"
            + "\n".join(f"- {m}" for m in taslak)
        )
    return "\n\n".join(parca) or "(henüz ortak not yok)"


def plan_istemi(gorev: str, yon: Yonlendirici, skiller: dict[str, Skill], sinirlar: Sinirlar,
                proje: str | None, onayli_memolar: list[str], onceki_hata: str = "") -> str:
    isciler = []
    for d in yon.durumlar.values():
        if not yon.kullanilabilir_mi(d.isci.id):
            continue
        kota = "bilinmiyor" if d.kota_yuzde is None else f"%{d.kota_yuzde:.0f} kaldı"
        guc = ", ".join(f"{k}={v:.2f}" for k, v in sorted(d.isci.guc.items(), key=lambda x: -x[1]))
        isciler.append(f"- {d.isci.id}: {d.isci.etiket} | kota: {kota} | güçlü yanlar: {guc}")
    skill_listesi = "\n".join(f"- {s.ad}: {s.aciklama}" for s in skiller.values()) or "(skill yok)"
    proje_satiri = f"Proje klasörü (ajanlar okuyabilir): {proje}" if proje else "Proje klasörü verilmedi."
    hata = f"\n\nÖNCEKİ PLANIN REDDEDİLDİ, şu hatayı düzelt: {onceki_hata}" if onceki_hata else ""
    return f"""Sen bir AI ekibinin liderisin. Kullanıcının işini alt görevlere böl ve her alt görev için
en uygun işçiyi (abonelik + model) seç. İşi kendin yapma; sadece planı JSON olarak ver.

KULLANICININ İŞİ:
{gorev}

{proje_satiri}

KULLANILABİLİR İŞÇİLER:
{chr(10).join(isciler)}

ORTAK SKİLLER (görevle gerçekten ilgiliyse görevin 'skiller' alanına adını yaz):
{skill_listesi}

ORTAK HAFIZA:
{_memo_metni(onayli_memolar, [])}

KURALLAR:
- En fazla {sinirlar.max_gorev} görev. Az ama anlamlı görev tercih et; basit iş tek görev olabilir.
- Birbirinden bağımsız görevlerin bağımlılığı olmasın: paralel çalışırlar.
- Bir görev başka görevin çıktısına ihtiyaç duyuyorsa onu 'bagimliliklar'a yaz.
- 'yetenek' şunlardan biri: {", ".join(YETENEKLER)}.
- 'isci' yukarıdaki listeden bir id olmalı; işin yeteneğine en uygun olanı seç, 'gerekce'de nedenini yaz.
  Aynı işte farklı modellerin güçlü yanlarını birlikte kullan (ör. analiz bir modelde, kod diğerinde).
- 'talimat' ajan için kendi başına anlaşılır, net ve eksiksiz olsun; ajan sadece kendi talimatını görür.
- Sonuçları birleştirme görevi ekleme; birleştirmeyi sen sonradan yapacaksın.
- Ajanlar şimdilik SALT OKUNUR çalışır: dosya değiştiremez, komut çalıştıramaz. Çıktıları metin olur.
- 'id' kısa olsun (harf, rakam, - ve _).{hata}
"""


def gorev_istemi(ana_gorev: str, plan: Plan, gorev: Gorev, bagimlilik_ciktilari: dict[str, tuple[str, Path]],
                 skiller: list[Skill], onayli: list[str], taslak: list[str], proje: str | None) -> str:
    diger = "\n".join(f"- {g.id} ({g.rol}): {g.baslik}" for g in plan.gorevler if g.id != gorev.id)
    bag = "\n\n".join(
        f"### {gid} çıktısı\n{_kes(metin, MAX_BAGIMLILIK_KARAKTER, yol)}"
        for gid, (metin, yol) in bagimlilik_ciktilari.items()
    )
    skill_metni = "\n\n".join(f"### Skill: {s.ad} ({s.yol})\n{s.icerik()}" for s in skiller)
    proje_satiri = (
        f"Çalışma klasörün proje klasörü: {proje}. Dosyaları okuyabilirsin, DEĞİŞTİREMEZSİN."
        if proje else "Bu iş için proje klasörü yok."
    )
    return f"""Sen bir AI ekibinde '{gorev.rol}' rolündesin. Ekip lideri sana aşağıdaki görevi verdi.

EKİBİN ANA İŞİ: {ana_gorev}
EKİP PLANI: {plan.ozet}
DİĞER GÖREVLER (başka ajanlar yapıyor, onları yapma):
{diger or "(yok)"}

SENİN GÖREVİN ({gorev.id}): {gorev.baslik}
{gorev.talimat}

{proje_satiri}

ORTAK HAFIZA:
{_memo_metni(onayli, taslak)}
{"" if not bag else chr(10) + "BAĞIMLI OLDUĞUN GÖREVLERİN ÇIKTILARI:" + chr(10) + bag}
{"" if not skill_metni else chr(10) + "KULLANMAN GEREKEN SKİLLER:" + chr(10) + skill_metni}

ÇIKTI KURALLARI:
- Sonucunu Markdown olarak ver; liderin birleştireceği şekilde net ve somut ol.
- Emin olmadığın şeyi kesinmiş gibi yazma; doğrulamadığını belirt.
- Diğer ajanların da bilmesi gereken kalıcı, önemli bulguları en sonda tek bir
  '## MEMO' başlığı altında kısa madde işaretleriyle yaz (yoksa bu bölümü ekleme).
"""


def birlestirme_istemi(ana_gorev: str, plan: Plan, sonuclar: dict[str, dict]) -> str:
    bolumler = []
    for g in plan.gorevler:
        s = sonuclar.get(g.id, {})
        if s.get("durum") == "tamam":
            bolumler.append(f"### {g.id} — {g.baslik} ({g.rol}, {s.get('isci')})\n{_kes(s['metin'], 20_000, s.get('yol'))}")
        else:
            bolumler.append(f"### {g.id} — {g.baslik}\n[Bu görev tamamlanamadı: {s.get('hata', s.get('durum'))}]")
    return f"""Sen ekip liderisin. Ekibin ajanları aşağıdaki çıktıları üretti. Bunları karşılaştır,
çelişkileri belirt, tekrarları ayıkla ve kullanıcının işine tek, tutarlı bir nihai sonuç yaz.

KULLANICININ İŞİ: {ana_gorev}
PLAN: {plan.ozet}

AJAN ÇIKTILARI:
{chr(10).join(bolumler)}

KURALLAR:
- Türkçe, Markdown. Önce kısa bir özet, sonra ayrıntılar.
- Tamamlanamayan görev varsa bunu açıkça yaz; eksik kısmı uydurma.
- Ajanların doğrulanmamış iddialarını kesin bilgi gibi sunma.
"""


def plan_json(plan: Plan) -> str:
    return json.dumps(
        {"ozet": plan.ozet, "gorevler": [g.__dict__ for g in plan.gorevler]}, ensure_ascii=False, indent=2
    )
