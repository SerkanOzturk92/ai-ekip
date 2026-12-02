"""Orkestratör: lider planlar, zamanlayıcı ajanları paralel/sıralı çalıştırır, lider birleştirir."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import istemler
from .adaptorler import Adaptor, CalismaSonucu, tum_surecleri_durdur
from .ayar import EkipAyari, Isci
from .gorev_grafigi import PLAN_SEMASI, Gorev, Plan, PlanHatasi, plan_coz
from .hafiza import Hafiza, memo_ayikla, simdi
from .skiller import Skill, skilleri_bul
from .yonlendirici import Yonlendirici

Bildirim = Callable[[str], None]


class EkipHatasi(RuntimeError):
    pass


@dataclass
class CalismaOzeti:
    calisma_id: str
    durum: str  # tamamlandi | kismen | basarisiz | iptal | reddedildi
    rapor_yolu: Path | None
    gorev_durumlari: dict[str, str]


class Orkestrator:
    def __init__(self, ayar: EkipAyari, adaptorler: dict[str, Adaptor], hafiza: Hafiza,
                 yonlendirici: Yonlendirici | None = None, bildir: Bildirim = print):
        self.ayar = ayar
        self.adaptorler = adaptorler
        self.hafiza = hafiza
        self.yon = yonlendirici or Yonlendirici(ayar, adaptorler)
        self.bildir = bildir
        self.skiller: dict[str, Skill] = skilleri_bul(ayar.skill_klasorleri)

    # ------------------------------------------------------------------ ana akış
    def calistir(self, gorev: str, proje: str | None = None,
                 onay: Callable[[Plan], bool] = lambda p: True) -> CalismaOzeti:
        cid = self.hafiza.calisma_olustur(gorev, proje)
        try:
            plan = self.planla(cid, gorev, proje)
            if not onay(plan):
                self.hafiza.calisma_guncelle(cid, durum="reddedildi", bitis=simdi())
                self.hafiza.olay(cid, "plan_reddedildi")
                return CalismaOzeti(cid, "reddedildi", None, {})
            self.hafiza.olay(cid, "plan_onaylandi")
            return self.yurut(cid, gorev, plan, proje)
        except KeyboardInterrupt:
            self.hafiza.calisma_guncelle(cid, durum="iptal", bitis=simdi())
            self.hafiza.olay(cid, "iptal", neden="kullanıcı durdurdu")
            raise
        except Exception as e:
            self.hafiza.calisma_guncelle(cid, durum="basarisiz", bitis=simdi())
            self.hafiza.olay(cid, "hata", mesaj=str(e))
            raise

    # ------------------------------------------------------------------ planlama
    def _lider_calistir(self, cid: str, prompt: str, sema: dict | None, asama: str) -> tuple[CalismaSonucu, Isci]:
        liderler = self.yon.lider_sirasi()
        if not liderler:
            raise EkipHatasi("Kullanılabilir lider modeli yok (ai-ekip doktor ile kontrol et).")
        son_hata = ""
        for lider in liderler:
            self.bildir(f"🧭 Lider ({lider.etiket}) {asama}...")
            s = self._guvenli_calistir(lider, prompt, self.hafiza.calisma_klasoru(cid), sema)
            self.hafiza.olay(cid, f"lider_{asama}", isci=lider.id, ok=s.ok, hata=s.hata, sure_sn=round(s.sure_sn, 1),
                             maliyet_usd=s.maliyet_usd)
            if s.ok:
                return s, lider
            son_hata = s.hata
            if s.limit_doldu:
                self.yon.disla(lider.id, "limit doldu")
            self.bildir(f"   ⚠ {lider.id} başarısız: {s.hata[:150]}")
        raise EkipHatasi(f"Hiçbir lider {asama} yapamadı. Son hata: {son_hata[:300]}")

    def planla(self, cid: str, gorev: str, proje: str | None) -> Plan:
        onayli = [m["icerik"] for m in self.hafiza.memolar("onayli")]
        hata = ""
        for _ in range(2):  # geçersiz planda bir kez düzeltme şansı
            prompt = istemler.plan_istemi(gorev, self.yon, self.skiller, self.ayar.sinirlar, proje, onayli, hata)
            s, lider = self._lider_calistir(cid, prompt, PLAN_SEMASI, "planlıyor")
            try:
                if s.yapisal is None:
                    raise PlanHatasi("Lider JSON plan döndürmedi.")
                plan = plan_coz(s.yapisal, self.ayar.sinirlar.max_gorev)
            except PlanHatasi as e:
                hata = str(e)
                self.hafiza.olay(cid, "plan_gecersiz", isci=lider.id, hata=hata)
                self.bildir(f"   ⚠ Plan geçersiz: {hata}")
                continue
            for g in plan.gorevler:
                g.skiller = [x for x in g.skiller if x in self.skiller]
                self.hafiza.gorev_ekle(cid, g)
            self.hafiza.calisma_guncelle(cid, durum="plan_hazir", plan_json=istemler.plan_json(plan))
            self.hafiza.olay(cid, "plan", lider=lider.id, gorev_sayisi=len(plan.gorevler))
            return plan
        raise EkipHatasi(f"Lider geçerli bir plan üretemedi: {hata}")

    # ------------------------------------------------------------------ yürütme
    def yurut(self, cid: str, ana_gorev: str, plan: Plan, proje: str | None) -> CalismaOzeti:
        self.hafiza.calisma_guncelle(cid, durum="calisiyor")
        gorevler = {g.id: g for g in plan.gorevler}
        durum = {gid: "bekliyor" for gid in gorevler}
        sonuclar: dict[str, dict] = {}
        aktif: dict[Future, str] = {}

        havuz = ThreadPoolExecutor(max_workers=self.ayar.sinirlar.max_paralel)
        try:
            while True:
                self._atlananlari_isaretle(cid, gorevler, durum, sonuclar)
                hazir = [gid for gid, g in gorevler.items() if durum[gid] == "bekliyor"
                         and all(durum[b] == "tamam" for b in g.bagimliliklar)]
                for gid in hazir:
                    if len(aktif) >= self.ayar.sinirlar.max_paralel:
                        break
                    durum[gid] = "calisiyor"
                    bag = {b: (sonuclar[b]["metin"], sonuclar[b]["yol"]) for b in gorevler[gid].bagimliliklar}
                    aktif[havuz.submit(self._gorev_calistir, cid, ana_gorev, plan, gorevler[gid], bag, proje)] = gid
                if not aktif:
                    break
                # kısa zaman aşımı: Windows'ta Ctrl+C'nin bekleme sırasında da yakalanabilmesi için
                bitti, _ = wait(list(aktif), timeout=0.5, return_when=FIRST_COMPLETED)
                for f in bitti:
                    gid = aktif.pop(f)
                    try:
                        sonuclar[gid] = f.result()
                    except Exception as e:  # beklenmeyen hata da görevi düşürür, sessizce yutulmaz
                        sonuclar[gid] = {"durum": "basarisiz", "hata": f"iç hata: {e}"}
                        self.hafiza.gorev_guncelle(cid, gid, durum="basarisiz", hata=str(e), bitis=simdi())
                    durum[gid] = sonuclar[gid]["durum"]
        except KeyboardInterrupt:
            olen = tum_surecleri_durdur()
            havuz.shutdown(wait=False, cancel_futures=True)
            for gid, d in durum.items():
                if d in ("calisiyor", "bekliyor"):
                    self.hafiza.gorev_guncelle(cid, gid, durum="iptal", bitis=simdi())
            self.hafiza.olay(cid, "acil_durdurma", oldurulen_surec=olen)
            raise
        havuz.shutdown(wait=True)

        tamam = [g for g, d in durum.items() if d == "tamam"]
        if not tamam:
            self.hafiza.calisma_guncelle(cid, durum="basarisiz", bitis=simdi())
            return CalismaOzeti(cid, "basarisiz", None, durum)

        genel = "tamamlandi" if len(tamam) == len(gorevler) else "kismen"
        rapor = self.hafiza.calisma_klasoru(cid) / "rapor.md"
        try:
            s, lider = self._lider_calistir(cid, istemler.birlestirme_istemi(ana_gorev, plan, sonuclar), None,
                                            "birleştiriyor")
            if not s.metin.strip():
                raise EkipHatasi("lider boş rapor döndürdü")
            rapor.write_text(s.metin, encoding="utf-8")
            lider_id = lider.id
        except EkipHatasi as e:
            # Birleştirme olmasa da tamamlanan çıktılar kaybolmaz: ham çıktılar rapora yazılır.
            genel, lider_id = "kismen", None
            self.bildir(f"   ⚠ Birleştirme yapılamadı ({e}); ajan çıktıları ham olarak rapora yazılıyor.")
            parcalar = [f"# Ham ajan çıktıları\n\n> Lider birleştirmesi yapılamadı: {e}\n"]
            for gid, sn in sonuclar.items():
                parcalar.append(f"## {gid} ({sn.get('durum')})\n\n{sn.get('metin') or sn.get('hata', '')}")
            rapor.write_text("\n\n".join(parcalar), encoding="utf-8")
        self.hafiza.calisma_guncelle(cid, durum=genel, rapor_yolu=str(rapor), bitis=simdi())
        self.hafiza.olay(cid, "rapor", lider=lider_id, yol=str(rapor), durum=genel)
        return CalismaOzeti(cid, genel, rapor, durum)

    def _atlananlari_isaretle(self, cid, gorevler: dict[str, Gorev], durum: dict[str, str], sonuclar) -> None:
        degisti = True
        while degisti:
            degisti = False
            for gid, g in gorevler.items():
                if durum[gid] != "bekliyor":
                    continue
                kotu = [b for b in g.bagimliliklar if durum[b] in ("basarisiz", "atlandi")]
                if kotu:
                    durum[gid] = "atlandi"
                    sonuclar[gid] = {"durum": "atlandi", "hata": f"bağımlılık tamamlanamadı: {kotu}"}
                    self.hafiza.gorev_guncelle(cid, gid, durum="atlandi", hata=f"bağımlılık: {kotu}", bitis=simdi())
                    self.hafiza.olay(cid, "gorev_atlandi", gorev=gid, neden=kotu)
                    self.bildir(f"⏭  {gid} atlandı (bağımlılık başarısız: {', '.join(kotu)})")
                    degisti = True

    def _gorev_calistir(self, cid: str, ana_gorev: str, plan: Plan, g: Gorev,
                        bag: dict[str, tuple[str, Path]], proje: str | None) -> dict:
        sira, aciklama = self.yon.sec(g.yetenek, g.isci)
        self.hafiza.olay(cid, "model_secimi", gorev=g.id, aday=[i.id for i in sira], aciklama=aciklama)
        if not sira:
            self.hafiza.gorev_guncelle(cid, g.id, durum="basarisiz", hata=aciklama, bitis=simdi())
            return {"durum": "basarisiz", "hata": aciklama}
        klasor = Path(proje) if proje else self.hafiza.calisma_klasoru(cid)
        skiller = [self.skiller[s] for s in g.skiller if s in self.skiller]
        son_hata = ""
        for deneme, isci in enumerate(sira, 1):
            onayli = [m["icerik"] for m in self.hafiza.memolar("onayli")]
            taslak = [m["icerik"] for m in self.hafiza.memolar("taslak", calisma=cid)]
            prompt = istemler.gorev_istemi(ana_gorev, plan, g, bag, skiller, onayli, taslak, proje)
            self.hafiza.gorev_guncelle(cid, g.id, isci=isci.id, durum="calisiyor", deneme=deneme, baslangic=simdi())
            self.hafiza.olay(cid, "gorev_basladi", gorev=g.id, isci=isci.id, model=isci.model, deneme=deneme)
            self.bildir(f"▶  {g.id} [{g.rol}] → {isci.etiket}" + (f" (deneme {deneme})" if deneme > 1 else ""))
            s = self._guvenli_calistir(isci, prompt, klasor, None)
            self.hafiza.olay(cid, "gorev_bitti", gorev=g.id, isci=isci.id, ok=s.ok, hata=s.hata[:500],
                             sure_sn=round(s.sure_sn, 1), kullanim=s.kullanim, maliyet_usd=s.maliyet_usd)
            if s.ok and s.metin.strip():
                yol = self.hafiza.calisma_klasoru(cid) / "ciktilar" / f"{g.id}.md"
                yol.parent.mkdir(parents=True, exist_ok=True)
                yol.write_text(s.metin, encoding="utf-8")
                for not_ in memo_ayikla(s.metin):
                    self.hafiza.memo_ekle(not_, "taslak", cid, g.id, isci.id)
                self.hafiza.gorev_guncelle(cid, g.id, durum="tamam", cikti_yolu=str(yol), hata=None, bitis=simdi())
                self.bildir(f"✔  {g.id} tamamlandı ({isci.id}, {s.sure_sn:.0f} sn)")
                return {"durum": "tamam", "metin": s.metin, "yol": yol, "isci": isci.id}
            son_hata = s.hata or "boş çıktı"
            if s.limit_doldu:
                self.yon.disla(isci.id, "limit doldu")
            self.bildir(f"   ⚠ {g.id}: {isci.id} başarısız: {son_hata[:150]}")
        self.hafiza.gorev_guncelle(cid, g.id, durum="basarisiz", hata=son_hata[:2000], bitis=simdi())
        self.bildir(f"✖  {g.id} başarısız")
        return {"durum": "basarisiz", "hata": son_hata}

    def _guvenli_calistir(self, isci: Isci, prompt: str, klasor: Path, sema: dict | None) -> CalismaSonucu:
        """Adaptörde beklenmeyen bir istisna olsa da yedek işçiye geçilebilsin."""
        try:
            return self._adaptor(isci).calistir(prompt, isci.model, klasor, True, sema,
                                                self.ayar.sinirlar.gorev_zaman_asimi_sn)
        except Exception as e:
            return CalismaSonucu(False, hata=f"adaptör hatası: {type(e).__name__}: {e}")

    def _adaptor(self, isci: Isci) -> Adaptor:
        try:
            return self.adaptorler[isci.adaptor]
        except KeyError:
            raise EkipHatasi(f"{isci.id} için adaptör yok: {isci.adaptor}") from None


def plan_tablosu(plan: Plan, yon: Yonlendirici) -> str:
    satirlar = [f"Plan: {plan.ozet}", ""]
    for katman_no, katman in enumerate(plan.sira_katmanlari(), 1):
        paralel = " (paralel)" if len(katman) > 1 else ""
        satirlar.append(f"Adım {katman_no}{paralel}:")
        for gid in katman:
            g = next(x for x in plan.gorevler if x.id == gid)
            sira, aciklama = yon.sec(g.yetenek, g.isci)
            isci = sira[0].etiket if sira else "— (uygun işçi yok)"
            bag = f" ← {', '.join(g.bagimliliklar)}" if g.bagimliliklar else ""
            skl = f" | skill: {', '.join(g.skiller)}" if g.skiller else ""
            satirlar.append(f"  • {g.id} [{g.rol}] {g.baslik}{bag}")
            satirlar.append(f"      model: {isci} — {g.gerekce or aciklama}{skl}")
    return "\n".join(satirlar)


