from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from ai_ekip.adaptorler import CalismaSonucu, Durum
from ai_ekip.ayar import ayar_coz
from ai_ekip.hafiza import Hafiza


class SahteAdaptor:
    """Gerçek CLI çağırmadan davranışı taklit eder."""

    def __init__(self, ad: str, cevaplar=None, kurulu=True, kota=None, gecikme=0.0):
        self.ad = ad
        self.cevaplar = cevaplar or (lambda prompt, model, sema: CalismaSonucu(True, f"{ad}:{model} çıktı"))
        self._kurulu = kurulu
        self._kota = kota
        self.gecikme = gecikme
        self.cagrilar: list[dict] = []
        self.ayni_anda = 0
        self.max_ayni_anda = 0
        self._kilit = threading.Lock()

    def durum(self, test_et=False):
        return Durum(self._kurulu, None, "sahte")

    def kota(self):
        return self._kota

    def calistir(self, prompt, model, calisma_klasoru, salt_okunur=True, sema=None, zaman_asimi_sn=900):
        with self._kilit:
            self.ayni_anda += 1
            self.max_ayni_anda = max(self.max_ayni_anda, self.ayni_anda)
            self.cagrilar.append({"prompt": prompt, "model": model, "sema": sema, "salt_okunur": salt_okunur})
        try:
            time.sleep(self.gecikme)
            return self.cevaplar(prompt, model, sema)
        finally:
            with self._kilit:
                self.ayni_anda -= 1


AYAR = {
    "lider": {"isci": "lider", "yedek": ["b"]},
    "sinirlar": {"max_gorev": 5, "max_paralel": 3, "max_deneme": 2, "min_kota_yuzde": 10},
    "isci": [
        {"id": "lider", "adaptor": "x", "model": "L", "guc": {"mimari": 0.9, "kod": 0.6}},
        {"id": "a", "adaptor": "x", "model": "A", "guc": {"kod": 0.95, "analiz": 0.5}},
        {"id": "b", "adaptor": "y", "model": "B", "guc": {"kod": 0.7, "analiz": 0.9}},
    ],
}


@pytest.fixture
def ayar():
    return ayar_coz(AYAR)


@pytest.fixture
def hafiza(tmp_path: Path):
    h = Hafiza(tmp_path / "veri")
    yield h
    h.kapat()
