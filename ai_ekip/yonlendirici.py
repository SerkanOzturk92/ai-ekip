"""Model yönlendirici: hangi işçiler kullanılabilir, bir yetenek için sıralama nedir.

Kota bilgisi sadece CLI gerçekten bildirirse kullanılır; bilinmiyorsa
"bilinmiyor" olarak kalır ve işçi elenmez.
"""
from __future__ import annotations

from dataclasses import dataclass

from .adaptorler import Adaptor, agy_kota_grubu
from .ayar import EkipAyari, Isci


@dataclass
class IsciDurumu:
    isci: Isci
    kullanilabilir: bool
    neden: str
    kota_yuzde: float | None  # None = bilinmiyor


class Yonlendirici:
    def __init__(self, ayar: EkipAyari, adaptorler: dict[str, Adaptor], kota_sorgula: bool = True):
        self.ayar = ayar
        self.adaptorler = adaptorler
        self.durumlar: dict[str, IsciDurumu] = {}
        self._gecici_dislanan: set[str] = set()
        self._tara(kota_sorgula)

    def _tara(self, kota_sorgula: bool) -> None:
        kotalar: dict[str, dict[str, float] | None] = {}
        for isci in self.ayar.isciler.values():
            adaptor = self.adaptorler.get(isci.adaptor)
            if adaptor is None:
                self.durumlar[isci.id] = IsciDurumu(isci, False, f"bilinmeyen adaptör '{isci.adaptor}'", None)
                continue
            if not getattr(adaptor, "destekleniyor", True):
                self.durumlar[isci.id] = IsciDurumu(isci, False, "adaptör henüz desteklenmiyor", None)
                continue
            d = adaptor.durum()
            if not d.kurulu:
                self.durumlar[isci.id] = IsciDurumu(isci, False, d.detay, None)
                continue
            if kota_sorgula and isci.adaptor not in kotalar:
                kotalar[isci.adaptor] = adaptor.kota()
            kota = kotalar.get(isci.adaptor)
            yuzde = None
            if kota is not None:
                grup = agy_kota_grubu(isci.model) if isci.adaptor == "agy" else isci.adaptor
                yuzde = kota.get(grup)
            if yuzde is not None and yuzde < self.ayar.sinirlar.min_kota_yuzde:
                self.durumlar[isci.id] = IsciDurumu(isci, False, f"kota düşük (%{yuzde:.0f})", yuzde)
                continue
            self.durumlar[isci.id] = IsciDurumu(isci, True, "hazır", yuzde)

    def kullanilabilir_mi(self, isci_id: str) -> bool:
        d = self.durumlar.get(isci_id)
        return bool(d and d.kullanilabilir and isci_id not in self._gecici_dislanan)

    def disla(self, isci_id: str, neden: str) -> None:
        """Limit dolan işçiyi bu çalışma boyunca seçimden çıkarır."""
        self._gecici_dislanan.add(isci_id)
        if isci_id in self.durumlar:
            self.durumlar[isci_id].neden = neden

    def sirala(self, yetenek: str) -> list[Isci]:
        adaylar = [d.isci for d in self.durumlar.values() if self.kullanilabilir_mi(d.isci.id)]
        return sorted(adaylar, key=lambda i: (-i.puan(yetenek), i.id))

    def sec(self, yetenek: str, tercih: str | None = None) -> tuple[list[Isci], str]:
        """Deneme sırasını ve açıklamasını döndürür. Tercih kullanılabilirse ilk sıradadır."""
        sira = self.sirala(yetenek)
        if not sira:
            return [], "kullanılabilir işçi yok"
        if tercih and self.kullanilabilir_mi(tercih):
            secilen = self.ayar.isci(tercih)
            sira = [secilen] + [i for i in sira if i.id != tercih]
            aciklama = f"lider seçti: {tercih} ({yetenek} {secilen.puan(yetenek):.2f})"
        else:
            neden = "" if not tercih else f"liderin seçtiği {tercih} kullanılamıyor; "
            aciklama = f"{neden}en yüksek '{yetenek}' puanı: {sira[0].id} ({sira[0].puan(yetenek):.2f})"
        return sira[: self.ayar.sinirlar.max_deneme], aciklama

    def lider_sirasi(self) -> list[Isci]:
        ids = (self.ayar.lider, *self.ayar.lider_yedek)
        return [self.ayar.isci(i) for i in ids if self.kullanilabilir_mi(i)]
