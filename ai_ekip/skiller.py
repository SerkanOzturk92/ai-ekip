"""Ortak skill kayıt sistemi: Agent Skills uyumlu SKILL.md klasörlerini okur."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MAX_SKILL_KARAKTER = 15_000


@dataclass(frozen=True)
class Skill:
    ad: str
    aciklama: str
    yol: Path  # SKILL.md

    def icerik(self) -> str:
        metin = self.yol.read_text(encoding="utf-8", errors="replace")
        if len(metin) > MAX_SKILL_KARAKTER:
            metin = metin[:MAX_SKILL_KARAKTER] + f"\n\n[... kısaltıldı; tamamı: {self.yol}]"
        return metin


def on_bilgi_oku(metin: str) -> dict[str, str]:
    """Basit YAML ön bilgisi (sadece üst seviye 'anahtar: değer' satırları)."""
    if not metin.startswith("---"):
        return {}
    son = metin.find("\n---", 3)
    if son == -1:
        return {}
    alanlar: dict[str, str] = {}
    for satir in metin[3:son].splitlines():
        if not satir or satir[0].isspace() or ":" not in satir:
            continue
        k, v = satir.split(":", 1)
        alanlar[k.strip()] = v.strip().strip("'\"")
    return alanlar


def skilleri_bul(klasorler: tuple[Path, ...] | list[Path]) -> dict[str, Skill]:
    """Önce gelen klasör aynı isimli skill'de önceliklidir."""
    bulunan: dict[str, Skill] = {}
    for kok in klasorler:
        if not Path(kok).is_dir():
            continue
        for skill_md in sorted(Path(kok).glob("*/SKILL.md")):
            bilgi = on_bilgi_oku(skill_md.read_text(encoding="utf-8", errors="replace"))
            ad = bilgi.get("name") or skill_md.parent.name
            if ad in bulunan:
                continue
            bulunan[ad] = Skill(ad, bilgi.get("description", "")[:300], skill_md)
    return bulunan
