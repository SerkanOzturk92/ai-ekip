"""Liderin ürettiği planı görev grafiğine çevirir ve doğrular."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .ayar import YETENEKLER

PLAN_SEMASI: dict = {
    "type": "object",
    "properties": {
        "ozet": {"type": "string"},
        "gorevler": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "baslik": {"type": "string"},
                    "rol": {"type": "string"},
                    "yetenek": {"type": "string", "enum": list(YETENEKLER)},
                    "isci": {"type": "string"},
                    "gerekce": {"type": "string"},
                    "bagimliliklar": {"type": "array", "items": {"type": "string"}},
                    "skiller": {"type": "array", "items": {"type": "string"}},
                    "talimat": {"type": "string"},
                },
                "required": ["id", "baslik", "rol", "yetenek", "isci", "bagimliliklar", "talimat"],
            },
        },
    },
    "required": ["ozet", "gorevler"],
}


class PlanHatasi(ValueError):
    pass


@dataclass
class Gorev:
    id: str
    baslik: str
    rol: str
    yetenek: str
    isci: str
    talimat: str
    bagimliliklar: list[str] = field(default_factory=list)
    skiller: list[str] = field(default_factory=list)
    gerekce: str = ""


@dataclass
class Plan:
    ozet: str
    gorevler: list[Gorev]

    def sira_katmanlari(self) -> list[list[str]]:
        """Aynı katmandaki görevler birbirinden bağımsızdır (paralel çalışabilir)."""
        kalan = {g.id: set(g.bagimliliklar) for g in self.gorevler}
        katmanlar: list[list[str]] = []
        while kalan:
            hazir = sorted(i for i, b in kalan.items() if not b)
            if not hazir:
                raise PlanHatasi("Döngüsel bağımlılık var: " + ", ".join(sorted(kalan)))
            katmanlar.append(hazir)
            for i in hazir:
                del kalan[i]
            for b in kalan.values():
                b.difference_update(hazir)
        return katmanlar


_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def plan_coz(ham: dict, max_gorev: int) -> Plan:
    if not isinstance(ham, dict) or not isinstance(ham.get("gorevler"), list):
        raise PlanHatasi("Plan 'gorevler' listesi içermiyor.")
    gorevler: list[Gorev] = []
    for g in ham["gorevler"]:
        if not isinstance(g, dict):
            raise PlanHatasi("Görev bir nesne değil.")
        try:
            gorev = Gorev(
                id=str(g["id"]).strip(),
                baslik=str(g["baslik"]).strip(),
                rol=str(g["rol"]).strip(),
                yetenek=str(g["yetenek"]).strip(),
                isci=str(g.get("isci", "")).strip(),
                talimat=str(g["talimat"]).strip(),
                bagimliliklar=[str(x).strip() for x in g.get("bagimliliklar") or []],
                skiller=[str(x).strip() for x in g.get("skiller") or []],
                gerekce=str(g.get("gerekce", "")).strip(),
            )
        except KeyError as e:
            raise PlanHatasi(f"Görevde eksik alan: {e}") from None
        if not _ID.match(gorev.id):
            raise PlanHatasi(f"Geçersiz görev id: {gorev.id!r}")
        if gorev.yetenek not in YETENEKLER:
            raise PlanHatasi(f"{gorev.id}: bilinmeyen yetenek {gorev.yetenek!r}")
        if not gorev.talimat:
            raise PlanHatasi(f"{gorev.id}: talimat boş")
        gorevler.append(gorev)
    plan_dogrula(Plan(str(ham.get("ozet", "")), gorevler), max_gorev)
    return Plan(str(ham.get("ozet", "")), gorevler)


def plan_dogrula(plan: Plan, max_gorev: int) -> None:
    if not plan.gorevler:
        raise PlanHatasi("Plan boş.")
    if len(plan.gorevler) > max_gorev:
        raise PlanHatasi(f"Plan {len(plan.gorevler)} görev içeriyor; sınır {max_gorev}.")
    ids = [g.id for g in plan.gorevler]
    tekrar = {i for i in ids if ids.count(i) > 1}
    if tekrar:
        raise PlanHatasi(f"Tekrarlanan görev id: {sorted(tekrar)}")
    for g in plan.gorevler:
        if g.id in g.bagimliliklar:
            raise PlanHatasi(f"{g.id} kendisine bağımlı.")
        eksik = [b for b in g.bagimliliklar if b not in ids]
        if eksik:
            raise PlanHatasi(f"{g.id}: tanımsız bağımlılık {eksik}")
    plan.sira_katmanlari()  # döngü kontrolü
