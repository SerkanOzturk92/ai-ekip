"""SQLite kalıcılığı: çalışmalar, görevler, olaylar ve ortak memo.

Ajanların yazdığı notlar 'taslak' olarak girer; kalıcı ortak hafızaya
ancak kullanıcı onaylayınca ('onayli') geçer.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

SEMA = """
CREATE TABLE IF NOT EXISTS calismalar (
    id TEXT PRIMARY KEY,
    gorev TEXT NOT NULL,
    proje TEXT,
    durum TEXT NOT NULL,
    plan_json TEXT,
    rapor_yolu TEXT,
    olusturma TEXT NOT NULL,
    bitis TEXT
);
CREATE TABLE IF NOT EXISTS gorevler (
    calisma_id TEXT NOT NULL REFERENCES calismalar(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    baslik TEXT NOT NULL,
    rol TEXT NOT NULL,
    yetenek TEXT NOT NULL,
    isci TEXT,
    durum TEXT NOT NULL,
    deneme INTEGER NOT NULL DEFAULT 0,
    cikti_yolu TEXT,
    hata TEXT,
    baslangic TEXT,
    bitis TEXT,
    PRIMARY KEY (calisma_id, id)
);
CREATE TABLE IF NOT EXISTS olaylar (
    sira INTEGER PRIMARY KEY AUTOINCREMENT,
    calisma_id TEXT NOT NULL REFERENCES calismalar(id) ON DELETE CASCADE,
    zaman TEXT NOT NULL,
    tur TEXT NOT NULL,
    veri TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS olaylar_calisma ON olaylar(calisma_id, sira);
CREATE TABLE IF NOT EXISTS memolar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    icerik TEXT NOT NULL,
    durum TEXT NOT NULL CHECK (durum IN ('taslak', 'onayli', 'reddedildi')),
    kaynak_calisma TEXT,
    kaynak_gorev TEXT,
    kaynak_isci TEXT,
    olusturma TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS memolar_durum ON memolar(durum);
"""


def simdi() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Hafiza:
    def __init__(self, klasor: Path):
        self.klasor = Path(klasor)
        self.klasor.mkdir(parents=True, exist_ok=True)
        self._kilit = threading.Lock()
        self._db = sqlite3.connect(self.klasor / "ekip.db", check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SEMA)

    def kapat(self) -> None:
        self._db.close()

    def _yaz(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._kilit:
            return self._db.execute(sql, args)

    def _oku(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._kilit:
            return self._db.execute(sql, args).fetchall()

    # --- çalışmalar -------------------------------------------------------
    def calisma_olustur(self, gorev: str, proje: str | None) -> str:
        cid = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self._yaz(
            "INSERT INTO calismalar (id, gorev, proje, durum, olusturma) VALUES (?,?,?,?,?)",
            (cid, gorev, proje, "planlaniyor", simdi()),
        )
        self.calisma_klasoru(cid).mkdir(parents=True, exist_ok=True)
        return cid

    def calisma_klasoru(self, cid: str) -> Path:
        return self.klasor / "calismalar" / cid

    def calisma_guncelle(self, cid: str, **alanlar) -> None:
        izinli = {"durum", "plan_json", "rapor_yolu", "bitis"}
        if not alanlar or set(alanlar) - izinli:
            raise ValueError(f"Geçersiz alan: {set(alanlar) - izinli}")
        sets = ", ".join(f"{k}=?" for k in alanlar)
        self._yaz(f"UPDATE calismalar SET {sets} WHERE id=?", (*alanlar.values(), cid))

    def calisma(self, cid: str) -> sqlite3.Row | None:
        r = self._oku("SELECT * FROM calismalar WHERE id=?", (cid,))
        return r[0] if r else None

    def calismalar(self, limit: int = 20) -> list[sqlite3.Row]:
        return self._oku("SELECT * FROM calismalar ORDER BY olusturma DESC LIMIT ?", (limit,))

    # --- görevler ---------------------------------------------------------
    def gorev_ekle(self, cid: str, g) -> None:
        self._yaz(
            "INSERT INTO gorevler (calisma_id, id, baslik, rol, yetenek, isci, durum) VALUES (?,?,?,?,?,?,?)",
            (cid, g.id, g.baslik, g.rol, g.yetenek, g.isci, "bekliyor"),
        )

    def gorev_guncelle(self, cid: str, gid: str, **alanlar) -> None:
        izinli = {"isci", "durum", "deneme", "cikti_yolu", "hata", "baslangic", "bitis"}
        if not alanlar or set(alanlar) - izinli:
            raise ValueError(f"Geçersiz alan: {set(alanlar) - izinli}")
        sets = ", ".join(f"{k}=?" for k in alanlar)
        self._yaz(f"UPDATE gorevler SET {sets} WHERE calisma_id=? AND id=?", (*alanlar.values(), cid, gid))

    def gorevler(self, cid: str) -> list[sqlite3.Row]:
        return self._oku("SELECT * FROM gorevler WHERE calisma_id=? ORDER BY rowid", (cid,))

    # --- olaylar ----------------------------------------------------------
    def olay(self, cid: str, tur: str, **veri) -> None:
        self._yaz(
            "INSERT INTO olaylar (calisma_id, zaman, tur, veri) VALUES (?,?,?,?)",
            (cid, simdi(), tur, json.dumps(veri, ensure_ascii=False, default=str)),
        )

    def olaylar(self, cid: str) -> list[sqlite3.Row]:
        return self._oku("SELECT * FROM olaylar WHERE calisma_id=? ORDER BY sira", (cid,))

    # --- memo -------------------------------------------------------------
    def memo_ekle(self, icerik: str, durum: str = "taslak", calisma: str | None = None,
                  gorev: str | None = None, isci: str | None = None) -> int:
        c = self._yaz(
            "INSERT INTO memolar (icerik, durum, kaynak_calisma, kaynak_gorev, kaynak_isci, olusturma)"
            " VALUES (?,?,?,?,?,?)",
            (icerik.strip(), durum, calisma, gorev, isci, simdi()),
        )
        return int(c.lastrowid)

    def memo_durum(self, mid: int, durum: str) -> bool:
        return self._yaz("UPDATE memolar SET durum=? WHERE id=?", (durum, mid)).rowcount == 1

    def memolar(self, durum: str | None = None, calisma: str | None = None) -> list[sqlite3.Row]:
        sql, args = "SELECT * FROM memolar WHERE 1=1", []
        if durum:
            sql += " AND durum=?"
            args.append(durum)
        if calisma:
            sql += " AND kaynak_calisma=?"
            args.append(calisma)
        return self._oku(sql + " ORDER BY id", tuple(args))


_MEMO_BOLUMU = re.compile(r"^#{1,3}\s*MEMO\s*$(.*?)(?=^#{1,3}\s|\Z)", re.MULTILINE | re.DOTALL | re.IGNORECASE)


def memo_ayikla(metin: str) -> list[str]:
    """Ajan çıktısındaki '## MEMO' bölümünden madde işaretli notları çıkarır."""
    notlar: list[str] = []
    for blok in _MEMO_BOLUMU.findall(metin):
        for satir in blok.splitlines():
            s = satir.strip()
            if s[:1] in "-*•" and len(s) > 2:
                notlar.append(s[1:].strip())
    return notlar
