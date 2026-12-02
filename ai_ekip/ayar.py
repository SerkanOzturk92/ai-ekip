"""Ekip ayarını (TOML) okur ve doğrular."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

YETENEKLER = ("kod", "mimari", "analiz", "arastirma", "yazim", "inceleme", "uzun_baglam")


class AyarHatasi(ValueError):
    pass


@dataclass(frozen=True)
class Isci:
    id: str
    etiket: str
    adaptor: str
    model: str
    guc: dict[str, float]

    def puan(self, yetenek: str) -> float:
        return float(self.guc.get(yetenek, 0.0))


@dataclass(frozen=True)
class Sinirlar:
    max_gorev: int = 8
    max_paralel: int = 3
    gorev_zaman_asimi_sn: int = 900
    min_kota_yuzde: int = 10
    max_deneme: int = 2


@dataclass(frozen=True)
class EkipAyari:
    lider: str
    lider_yedek: tuple[str, ...]
    sinirlar: Sinirlar
    isciler: dict[str, Isci]
    skill_klasorleri: tuple[Path, ...] = field(default_factory=tuple)

    def isci(self, isci_id: str) -> Isci:
        try:
            return self.isciler[isci_id]
        except KeyError:
            raise AyarHatasi(f"Tanımsız işçi: {isci_id}") from None


def veri_klasoru() -> Path:
    """Çalışma kayıtları, veritabanı ve kişisel skiller burada tutulur."""
    return Path(os.environ.get("AI_EKIP_HOME", Path.home() / ".ai-ekip")).expanduser()


def _ham_oku(yol: Path | None) -> dict:
    if yol is not None:
        return tomllib.loads(Path(yol).read_text(encoding="utf-8"))
    yerel = Path.cwd() / "ekip.local.toml"
    if yerel.exists():
        return tomllib.loads(yerel.read_text(encoding="utf-8"))
    ev = veri_klasoru() / "ekip.toml"
    if ev.exists():
        return tomllib.loads(ev.read_text(encoding="utf-8"))
    metin = resources.files("ai_ekip").joinpath("varsayilan_ekip.toml").read_text(encoding="utf-8")
    return tomllib.loads(metin)


def ayar_yukle(yol: Path | None = None) -> EkipAyari:
    return ayar_coz(_ham_oku(yol))


def ayar_coz(ham: dict) -> EkipAyari:
    isciler: dict[str, Isci] = {}
    for g in ham.get("isci", []):
        try:
            isci = Isci(
                id=str(g["id"]),
                etiket=str(g.get("etiket", g["id"])),
                adaptor=str(g["adaptor"]),
                model=str(g.get("model", "")),
                guc={str(k): float(v) for k, v in dict(g.get("guc", {})).items()},
            )
        except KeyError as e:
            raise AyarHatasi(f"İşçi tanımında eksik alan: {e}") from None
        if isci.id in isciler:
            raise AyarHatasi(f"Aynı işçi iki kez tanımlı: {isci.id}")
        bilinmeyen = set(isci.guc) - set(YETENEKLER)
        if bilinmeyen:
            raise AyarHatasi(f"{isci.id}: bilinmeyen yetenek(ler) {sorted(bilinmeyen)}")
        isciler[isci.id] = isci
    if not isciler:
        raise AyarHatasi("Ayarda hiç işçi yok.")

    lider = ham.get("lider", {})
    lider_id = str(lider.get("isci", next(iter(isciler))))
    yedek = tuple(str(x) for x in lider.get("yedek", []))
    for i in (lider_id, *yedek):
        if i not in isciler:
            raise AyarHatasi(f"Lider/yedek olarak verilen işçi tanımlı değil: {i}")

    s = ham.get("sinirlar", {})
    sinirlar = Sinirlar(**{k: int(v) for k, v in s.items() if k in Sinirlar.__dataclass_fields__})
    if sinirlar.max_paralel < 1 or sinirlar.max_gorev < 1:
        raise AyarHatasi("max_paralel ve max_gorev en az 1 olmalı.")

    klasorler = tuple(Path(os.path.expanduser(k)) for k in ham.get("skiller", {}).get("klasorler", []))
    return EkipAyari(lider_id, yedek, sinirlar, isciler, klasorler)
