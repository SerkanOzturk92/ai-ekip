from __future__ import annotations

from ai_ekip.adaptorler import CalismaSonucu
from ai_ekip.orkestrator import Orkestrator
from ai_ekip.yonlendirici import Yonlendirici

from .conftest import SahteAdaptor


def _plan(*gorevler):
    return {"ozet": "test planı", "gorevler": list(gorevler)}


def _g(id, isci, dep=(), yetenek="kod"):
    return {"id": id, "baslik": id, "rol": f"rol-{id}", "yetenek": yetenek, "isci": isci,
            "bagimliliklar": list(dep), "talimat": f"{id} talimatı"}


def _kur(ayar, hafiza, plan, x_davranis=None, y_davranis=None, gecikme=0.0):
    def lider_veya(davranis):
        def cevap(prompt, model, sema):
            if sema is not None:
                return CalismaSonucu(True, "{}", plan)
            if prompt.startswith("Sen ekip liderisin"):
                return CalismaSonucu(True, "# Nihai rapor\n" + prompt[-200:])
            return davranis(prompt, model, sema) if davranis else CalismaSonucu(True, f"{model} çıktısı")
        return cevap

    x = SahteAdaptor("x", lider_veya(x_davranis), gecikme=gecikme)
    y = SahteAdaptor("y", lider_veya(y_davranis), gecikme=gecikme)
    adaptorler = {"x": x, "y": y}
    ork = Orkestrator(ayar, adaptorler, hafiza, Yonlendirici(ayar, adaptorler), bildir=lambda m: None)
    ork.skiller = {}
    return ork, x, y


def test_paralel_ve_bagimli_calisma_rapor_uretir(ayar, hafiza):
    plan = _plan(_g("analiz", "b", yetenek="analiz"), _g("kod", "a"), _g("inceleme", "b", ["analiz", "kod"]))
    ork, x, y = _kur(ayar, hafiza, plan, gecikme=0.2)
    ozet = ork.calistir("iş")
    assert ozet.durum == "tamamlandi"
    assert ozet.rapor_yolu.read_text(encoding="utf-8").startswith("# Nihai rapor")
    # analiz (y) ve kod (x) aynı anda çalışmış olmalı
    gorev_cagrilari = [c for a in (x, y) for c in a.cagrilar if c["sema"] is None and "SENİN GÖREVİN" in c["prompt"]]
    assert len(gorev_cagrilari) == 3
    inceleme = next(c for c in gorev_cagrilari if "SENİN GÖREVİN (inceleme)" in c["prompt"])
    assert "analiz çıktısı" in inceleme["prompt"] and "kod çıktısı" in inceleme["prompt"]
    assert all(c["salt_okunur"] for a in (x, y) for c in a.cagrilar)
    olaylar = [o["tur"] for o in hafiza.olaylar(ozet.calisma_id)]
    assert "plan" in olaylar and olaylar.count("model_secimi") == 3 and olaylar[-1] == "rapor"


def test_bagimsiz_gorevler_gercekten_paralel(ayar, hafiza):
    plan = _plan(_g("k1", "a"), _g("k2", "a"), _g("k3", "a"))
    ork, x, _ = _kur(ayar, hafiza, plan, gecikme=0.3)
    assert ork.calistir("iş").durum == "tamamlandi"
    assert x.max_ayni_anda >= 2


def test_limit_dolunca_yedek_isciye_gecer(ayar, hafiza):
    plan = _plan(_g("kod", "a"))
    limit = lambda p, m, s: CalismaSonucu(False, hata="usage limit reached", limit_doldu=True)
    ork, x, y = _kur(ayar, hafiza, plan, x_davranis=limit)
    ozet = ork.calistir("iş")
    assert ozet.durum == "tamamlandi"
    gorev = hafiza.gorevler(ozet.calisma_id)[0]
    assert gorev["isci"] == "b" and gorev["deneme"] == 2
    assert not ork.yon.kullanilabilir_mi("a")


def test_basarisiz_bagimlilik_sonrakileri_atlar_ve_kismen_biter(ayar, hafiza):
    plan = _plan(_g("analiz", "b", yetenek="analiz"), _g("kod", "a", ["analiz"]), _g("bagimsiz", "a"))
    hep_hata = lambda p, m, s: CalismaSonucu(False, hata="çöktü")
    ork, _, _ = _kur(ayar, hafiza, plan, x_davranis=None, y_davranis=hep_hata)
    # analiz önce b'de (y) sonra a'da (x) denenir; ikisini de düşürmek için x'te de analiz başarısız olsun
    ork.adaptorler["x"].cevaplar = (lambda eski: (lambda p, m, s: CalismaSonucu(False, hata="çöktü")
                                                  if "SENİN GÖREVİN (analiz)" in p else eski(p, m, s)))(ork.adaptorler["x"].cevaplar)
    ozet = ork.calistir("iş")
    assert ozet.gorev_durumlari == {"analiz": "basarisiz", "kod": "atlandi", "bagimsiz": "tamam"}
    assert ozet.durum == "kismen"
    rapor_istemi = [c["prompt"] for c in ork.adaptorler["x"].cagrilar if c["prompt"].startswith("Sen ekip liderisin")]
    assert "tamamlanamadı" in rapor_istemi[0]


def test_memo_taslak_olarak_kaydedilir_ve_sonraki_ajana_gider(ayar, hafiza):
    plan = _plan(_g("analiz", "b", yetenek="analiz"), _g("kod", "a", ["analiz"]))
    analiz = lambda p, m, s: CalismaSonucu(True, "bulgular\n\n## MEMO\n- Veritabanı PostgreSQL")
    ork, x, _ = _kur(ayar, hafiza, plan, y_davranis=analiz)
    ozet = ork.calistir("iş")
    taslak = hafiza.memolar("taslak", calisma=ozet.calisma_id)
    assert [m["icerik"] for m in taslak] == ["Veritabanı PostgreSQL"]
    kod_istemi = next(c["prompt"] for c in x.cagrilar if "SENİN GÖREVİN (kod)" in c["prompt"])
    assert "taslak notlar" in kod_istemi and "Veritabanı PostgreSQL" in kod_istemi


def test_plan_reddedilirse_calismaz(ayar, hafiza):
    ork, x, _ = _kur(ayar, hafiza, _plan(_g("kod", "a")))
    ozet = ork.calistir("iş", onay=lambda p: False)
    assert ozet.durum == "reddedildi"
    assert all(c["sema"] is not None for c in x.cagrilar)  # sadece planlama çağrısı


def test_gecersiz_plan_bir_kez_duzeltilir(ayar, hafiza):
    iyi = _plan(_g("kod", "a"))
    kotu = _plan(_g("a", "a", ["b"]), _g("b", "a", ["a"]))
    sayac = {"n": 0}

    def cevap(prompt, model, sema):
        if sema is not None:
            sayac["n"] += 1
            return CalismaSonucu(True, "{}", kotu if sayac["n"] == 1 else iyi)
        return CalismaSonucu(True, "çıktı")

    ork, x, _ = _kur(ayar, hafiza, iyi)
    x.cevaplar = cevap
    assert ork.calistir("iş").durum == "tamamlandi"
    assert sayac["n"] == 2
    assert "Döngüsel" in [c for c in x.cagrilar if c["sema"]][1]["prompt"]


def test_birlestirme_basarisizsa_ham_cikti_raporlanir(ayar, hafiza):
    plan = _plan(_g("kod", "a"))
    ork, x, y = _kur(ayar, hafiza, plan)
    for a in (x, y):
        eski = a.cevaplar
        a.cevaplar = (lambda e: lambda p, m, s: CalismaSonucu(False, hata="çöktü")
                      if p.startswith("Sen ekip liderisin") else e(p, m, s))(eski)
    ozet = ork.calistir("iş")
    assert ozet.durum == "kismen"
    metin = ozet.rapor_yolu.read_text(encoding="utf-8")
    assert "Ham ajan çıktıları" in metin and "A çıktısı" in metin


def test_adaptor_istisnasi_yedek_isciye_gecer(ayar, hafiza):
    plan = _plan(_g("kod", "a"))

    def patla(p, m, s):
        raise OSError("WinError 206")

    ork, x, y = _kur(ayar, hafiza, plan, x_davranis=patla)
    ozet = ork.calistir("iş")
    assert ozet.durum == "tamamlandi"
    assert hafiza.gorevler(ozet.calisma_id)[0]["isci"] == "b"
