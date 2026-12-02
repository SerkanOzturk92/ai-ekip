"""ai-ekip komut satırı."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .adaptorler import varsayilan_adaptorler
from .ayar import AyarHatasi, ayar_yukle, veri_klasoru
from .hafiza import Hafiza
from .orkestrator import EkipHatasi, Orkestrator, plan_tablosu
from .skiller import skilleri_bul
from .yonlendirici import Yonlendirici


def _utf8() -> None:
    for akim in (sys.stdout, sys.stderr):
        if hasattr(akim, "reconfigure"):
            akim.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)


def komut_doktor(args) -> int:
    ayar = ayar_yukle(args.ayar)
    adaptorler = varsayilan_adaptorler()
    print("Abonelikler (CLI'lar):")
    for ad, a in adaptorler.items():
        d = a.durum(test_et=args.test)
        isaret = "✅" if d.kurulu and d.giris_tamam is not False else "❌"
        print(f"  {isaret} {ad:7} {d.detay}")
        kota = a.kota() if d.kurulu else None
        if kota:
            for grup, yuzde in kota.items():
                print(f"       kota: {grup}: %{yuzde:.0f} kaldı")
    yon = Yonlendirici(ayar, adaptorler)
    print("\nİşçiler (abonelik + model):")
    for d in yon.durumlar.values():
        isaret = "✅" if d.kullanilabilir else "❌"
        lider = " 🧭lider" if d.isci.id == ayar.lider else ""
        print(f"  {isaret} {d.isci.id:20} {d.isci.etiket} — {d.neden}{lider}")
    skiller = skilleri_bul(ayar.skill_klasorleri)
    print(f"\nOrtak skiller: {len(skiller)} adet ({', '.join(str(k) for k in ayar.skill_klasorleri)})")
    print(f"Veri klasörü: {veri_klasoru()}")
    if not args.test:
        print("\nGiriş kontrolü için: ai-ekip doktor --test (her CLI'a küçük bir istek gönderir)")
    return 0


def komut_calistir(args) -> int:
    ayar = ayar_yukle(args.ayar)
    gorev = " ".join(args.gorev).strip()
    if not gorev:
        print("Görev metni boş.", file=sys.stderr)
        return 2
    proje = None
    if args.proje:
        p = Path(args.proje).resolve()
        if not p.is_dir():
            print(f"Proje klasörü bulunamadı: {p}", file=sys.stderr)
            return 2
        proje = str(p)
    hafiza = Hafiza(veri_klasoru())
    ork = Orkestrator(ayar, varsayilan_adaptorler(), hafiza)

    def onay(plan) -> bool:
        print("\n" + plan_tablosu(plan, ork.yon) + "\n")
        if args.sadece_plan:
            return False
        if args.evet:
            return True
        try:
            return input("Bu planla başlansın mı? [e/H] ").strip().lower() in ("e", "evet", "y", "yes")
        except EOFError:
            return False

    try:
        ozet = ork.calistir(gorev, proje, onay)
    except KeyboardInterrupt:
        print("\n⛔ Durduruldu. Çalışma 'iptal' olarak kaydedildi.")
        return 130
    except EkipHatasi as e:
        print(f"\n✖ {e}", file=sys.stderr)
        return 1
    print(f"\nÇalışma: {ozet.calisma_id} — durum: {ozet.durum}")
    if ozet.rapor_yolu:
        print(f"Rapor: {ozet.rapor_yolu}")
    taslak = hafiza.memolar("taslak", calisma=ozet.calisma_id)
    if taslak:
        print(f"{len(taslak)} taslak memo onay bekliyor: ai-ekip memo liste")
    return 0 if ozet.durum in ("tamamlandi", "reddedildi") else 1


def komut_gecmis(args) -> int:
    hafiza = Hafiza(veri_klasoru())
    if not args.calisma:
        for c in hafiza.calismalar(args.limit):
            print(f"{c['id']}  {c['durum']:11} {c['gorev'][:70]}")
        return 0
    c = hafiza.calisma(args.calisma)
    if c is None:
        print("Çalışma bulunamadı.", file=sys.stderr)
        return 1
    print(f"{c['id']} — {c['durum']}\nGörev: {c['gorev']}\nProje: {c['proje'] or '-'}\nRapor: {c['rapor_yolu'] or '-'}\n")
    for g in hafiza.gorevler(c["id"]):
        print(f"  {g['id']:14} {g['durum']:10} {g['isci'] or '-':20} {g['baslik']}" + (f"\n      hata: {g['hata'][:200]}" if g["hata"] else ""))
    if args.olaylar:
        print("\nOlaylar:")
        for o in hafiza.olaylar(c["id"]):
            print(f"  {o['zaman']} {o['tur']:16} {o['veri'][:200]}")
    return 0


def komut_memo(args) -> int:
    hafiza = Hafiza(veri_klasoru())
    if args.islem == "liste":
        for m in hafiza.memolar(None if args.hepsi else "taslak"):
            print(f"#{m['id']:<4} [{m['durum']}] {m['icerik']}  ({m['kaynak_isci'] or 'kullanıcı'}, {m['kaynak_gorev'] or '-'})")
        return 0
    if args.islem == "ekle":
        mid = hafiza.memo_ekle(" ".join(args.deger), "onayli")
        print(f"#{mid} eklendi (onaylı).")
        return 0
    durum = "onayli" if args.islem == "onayla" else "reddedildi"
    hatali = [i for i in args.deger if not hafiza.memo_durum(int(i), durum)]
    if hatali:
        print(f"Bulunamadı: {hatali}", file=sys.stderr)
        return 1
    print(f"{len(args.deger)} memo → {durum}")
    return 0


def komut_skiller(args) -> int:
    ayar = ayar_yukle(args.ayar)
    for s in skilleri_bul(ayar.skill_klasorleri).values():
        print(f"- {s.ad}: {s.aciklama[:110]}")
    return 0


def ayristirici() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ai-ekip", description="Kendi AI aboneliklerinle çok modelli ajan ekibi.")
    p.add_argument("--ayar", type=Path, help="ekip TOML dosyası (varsayılan: ./ekip.local.toml, ~/.ai-ekip/ekip.toml, gömülü)")
    alt = p.add_subparsers(dest="komut", required=True)

    d = alt.add_parser("doktor", help="kurulu CLI'lar, girişler, kotalar ve işçiler")
    d.add_argument("--test", action="store_true", help="her CLI'a küçük bir test isteği gönder")
    d.set_defaults(f=komut_doktor)

    c = alt.add_parser("calistir", help="ekibe bir iş ver")
    c.add_argument("gorev", nargs="+")
    c.add_argument("--proje", help="ajanların okuyabileceği proje klasörü")
    c.add_argument("--evet", action="store_true", help="planı sormadan onayla")
    c.add_argument("--sadece-plan", action="store_true", help="planı göster, çalıştırma")
    c.set_defaults(f=komut_calistir)

    g = alt.add_parser("gecmis", help="geçmiş çalışmalar")
    g.add_argument("calisma", nargs="?")
    g.add_argument("--olaylar", action="store_true")
    g.add_argument("--limit", type=int, default=20)
    g.set_defaults(f=komut_gecmis)

    m = alt.add_parser("memo", help="ortak hafıza: liste | onayla ID.. | reddet ID.. | ekle METİN")
    m.add_argument("islem", choices=["liste", "onayla", "reddet", "ekle"])
    m.add_argument("deger", nargs="*")
    m.add_argument("--hepsi", action="store_true")
    m.set_defaults(f=komut_memo)

    s = alt.add_parser("skiller", help="ortak skilleri listele")
    s.set_defaults(f=komut_skiller)
    return p


def main(argv: list[str] | None = None) -> int:
    _utf8()
    args = ayristirici().parse_args(argv)
    try:
        return int(args.f(args))
    except AyarHatasi as e:
        print(f"Ayar hatası: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
