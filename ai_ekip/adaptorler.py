"""Abonelik adaptörleri: resmi CLI'ları alt süreç olarak çalıştırır.

Her adaptör kendi girişini kullanan resmi bir CLI'ı sarar. Uygulama hiçbir
oturum bilgisine (cookie, token) dokunmaz; giriş kullanıcı tarafından CLI'ın
kendisinde bir kez yapılır.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from .ayar import veri_klasoru

# Windows komut satırı ~32k karakterle sınırlı; prompt'u argümanla alan
# CLI'larda bunu aşan prompt dosyaya yazılıp ajandan okuması istenir.
MAX_ARG_PROMPT = 24_000

_LIMIT_IPUCLARI = re.compile(
    r"rate.?limit|usage limit|quota exceeded|out of quota|429|limit reached|resource.?exhausted|too many requests",
    re.IGNORECASE,
)


@dataclass
class CalismaSonucu:
    ok: bool
    metin: str = ""
    yapisal: dict | None = None
    hata: str = ""
    limit_doldu: bool = False
    sure_sn: float = 0.0
    kullanim: dict = field(default_factory=dict)
    maliyet_usd: float | None = None  # sadece CLI bildirirse; asla tahmin edilmez


@dataclass
class Durum:
    kurulu: bool
    giris_tamam: bool | None  # None = kontrol edilmedi
    detay: str = ""


class Adaptor(Protocol):
    ad: str

    def durum(self, test_et: bool = False) -> Durum: ...

    def kota(self) -> dict[str, float] | None: ...

    def calistir(
        self,
        prompt: str,
        model: str,
        calisma_klasoru: Path,
        salt_okunur: bool = True,
        sema: dict | None = None,
        zaman_asimi_sn: int = 900,
    ) -> CalismaSonucu: ...


Calistirici = Callable[..., subprocess.CompletedProcess]


_SURECLER: set[subprocess.Popen] = set()
_SUREC_KILIDI = threading.Lock()


def _agaci_oldur(p: subprocess.Popen) -> None:
    """Süreci ve alt süreçlerini öldürür (Windows'ta torun süreçler pipe'ı açık tutmasın)."""
    if p.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    else:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            p.kill()


def tum_surecleri_durdur() -> int:
    """Acil durdurma: çalışan bütün ajan süreçlerini öldürür."""
    with _SUREC_KILIDI:
        surecler = list(_SURECLER)
    for p in surecler:
        _agaci_oldur(p)
    return len(surecler)


def _calistir(cmd: list[str], girdi: str | None, cwd: Path, zaman_asimi: int) -> subprocess.CompletedProcess:
    ek = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    p = subprocess.Popen(
        cmd, cwd=str(cwd), stdin=subprocess.PIPE if girdi is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **ek,
    )
    with _SUREC_KILIDI:
        _SURECLER.add(p)
    try:
        out, err = p.communicate(girdi, timeout=zaman_asimi)
    except subprocess.TimeoutExpired:
        _agaci_oldur(p)
        p.communicate()
        raise
    finally:
        with _SUREC_KILIDI:
            _SURECLER.discard(p)
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def _limit_mi(*metinler: str) -> bool:
    return any(m and _LIMIT_IPUCLARI.search(m) for m in metinler)


def _json_bul(metin: str) -> dict | None:
    """Metindeki ilk geçerli JSON nesnesini bulur (```json bloğu dahil)."""
    blok = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", metin, re.DOTALL)
    adaylar = [blok.group(1)] if blok else []
    bas = metin.find("{")
    if bas != -1:
        adaylar.append(metin[bas : metin.rfind("}") + 1])
    for a in adaylar:
        try:
            d = json.loads(a)
            if isinstance(d, dict):
                return d
        except json.JSONDecodeError:
            continue
    return None


class ClaudeAdaptor:
    """Claude Code CLI (`claude -p`). Prompt stdin'den gider."""

    ad = "claude"

    def __init__(self, calistirici: Calistirici = _calistir, ikili: str | None = None):
        self._calistirici = calistirici
        self._ikili = ikili or shutil.which("claude")

    def durum(self, test_et: bool = False) -> Durum:
        if not self._ikili:
            return Durum(False, None, "claude CLI bulunamadı (https://claude.com/claude-code)")
        if not test_et:
            return Durum(True, None, self._ikili)
        s = self.calistir("Sadece OK yaz.", "haiku", Path.cwd(), zaman_asimi_sn=120)
        return Durum(True, s.ok, "giriş tamam" if s.ok else f"test başarısız: {s.hata[:200]}")

    def kota(self) -> dict[str, float] | None:
        return None  # Claude Code başsız modda kalan kotayı bildirmiyor: bilinmiyor.

    def calistir(self, prompt, model, calisma_klasoru, salt_okunur=True, sema=None, zaman_asimi_sn=900):
        if not self._ikili:
            return CalismaSonucu(False, hata="claude CLI kurulu değil")
        cmd = [self._ikili, "-p", "--output-format", "json", "--no-session-persistence"]
        if model:
            cmd += ["--model", model]
        if salt_okunur:
            cmd += ["--tools", "Read,Glob,Grep"]
        if sema is not None:
            cmd += ["--json-schema", json.dumps(sema, ensure_ascii=False)]
        t0 = time.monotonic()
        try:
            p = self._calistirici(cmd, prompt, Path(calisma_klasoru), zaman_asimi_sn)
        except subprocess.TimeoutExpired:
            return CalismaSonucu(False, hata=f"zaman aşımı ({zaman_asimi_sn} sn)", sure_sn=time.monotonic() - t0)
        except OSError as e:
            return CalismaSonucu(False, hata=f"claude başlatılamadı: {e}", sure_sn=time.monotonic() - t0)
        sure = time.monotonic() - t0
        try:
            d = json.loads(p.stdout)
        except json.JSONDecodeError:
            hata = (p.stderr or p.stdout or "boş çıktı").strip()
            return CalismaSonucu(False, hata=hata[:2000], limit_doldu=_limit_mi(p.stderr), sure_sn=sure)
        metin = str(d.get("result") or "")
        if d.get("is_error") or p.returncode != 0:
            hata = metin or str(d.get("subtype") or "bilinmeyen hata")
            # hata durumunda 'result' modelin değil CLI'ın mesajıdır
            limit = d.get("api_error_status") == 429 or _limit_mi(p.stderr, hata)
            return CalismaSonucu(False, metin, hata=hata[:2000], limit_doldu=limit, sure_sn=sure)
        yapisal = d.get("structured_output")
        if sema is not None and not isinstance(yapisal, dict):
            yapisal = _json_bul(metin)
        return CalismaSonucu(
            True, metin, yapisal, sure_sn=sure,
            kullanim=dict(d.get("usage") or {}), maliyet_usd=d.get("total_cost_usd"),
        )


class AntigravityAdaptor:
    """Antigravity CLI (`agy -p`). Gemini ve Antigravity kotasındaki diğer modeller."""

    ad = "agy"

    def __init__(self, calistirici: Calistirici = _calistir, ikili: str | None = None):
        self._calistirici = calistirici
        self._ikili = ikili or shutil.which("agy")

    def durum(self, test_et: bool = False) -> Durum:
        if not self._ikili:
            return Durum(False, None, "agy (Antigravity CLI) bulunamadı")
        if not test_et:
            return Durum(True, None, self._ikili)
        s = self.calistir("Sadece OK yaz.", "", Path.cwd(), zaman_asimi_sn=120)
        return Durum(True, s.ok, "giriş tamam" if s.ok else f"test başarısız: {s.hata[:200]}")

    def kota(self) -> dict[str, float] | None:
        """`agy usage` çıktısından kalan yüzdeleri okur. Okunamazsa None (bilinmiyor)."""
        if not self._ikili:
            return None
        try:
            p = self._calistirici([self._ikili, "usage"], None, Path.cwd(), 60)
        except (subprocess.TimeoutExpired, OSError):
            return None
        return kota_coz(p.stdout)

    def calistir(self, prompt, model, calisma_klasoru, salt_okunur=True, sema=None, zaman_asimi_sn=900):
        if not self._ikili:
            return CalismaSonucu(False, hata="agy kurulu değil")
        klasor = Path(calisma_klasoru)
        if sema is not None:
            prompt += (
                "\n\nCevabını SADECE şu JSON şemasına uyan tek bir JSON nesnesi olarak ver, "
                "başka metin ekleme:\n" + json.dumps(sema, ensure_ascii=False)
            )
        gecici = None
        ek_klasor: list[str] = []
        if len(prompt) > MAX_ARG_PROMPT:
            # Talimat dosyası proje klasörüne değil uygulamanın kendi klasörüne yazılır.
            talimat_klasoru = veri_klasoru() / "talimatlar"
            talimat_klasoru.mkdir(parents=True, exist_ok=True)
            ek_klasor = ["--add-dir", str(talimat_klasoru)]
            gecici = tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", suffix=".md", prefix="talimat-", dir=talimat_klasoru, delete=False
            )
            gecici.write(prompt)
            gecici.close()
            prompt = (
                f"Talimatlarının tamamı şu dosyada: {gecici.name}\n"
                "Önce bu dosyayı baştan sona oku, sonra oradaki görevi eksiksiz uygula."
            )
        cmd = [self._ikili, "--output-format", "json", "--print-timeout", f"{zaman_asimi_sn}s",
               "--mode", "plan" if salt_okunur else "accept-edits", *ek_klasor]
        if model:
            cmd += ["--model", model]
        cmd += ["-p", prompt]
        t0 = time.monotonic()
        try:
            p = self._calistirici(cmd, None, klasor, zaman_asimi_sn + 60)
        except subprocess.TimeoutExpired:
            return CalismaSonucu(False, hata=f"zaman aşımı ({zaman_asimi_sn} sn)", sure_sn=time.monotonic() - t0)
        except OSError as e:
            return CalismaSonucu(False, hata=f"agy başlatılamadı: {e}", sure_sn=time.monotonic() - t0)
        finally:
            if gecici is not None:
                Path(gecici.name).unlink(missing_ok=True)
        sure = time.monotonic() - t0
        d = _json_bul(p.stdout or "")
        if d is None or "status" not in d:
            hata = (p.stderr or p.stdout or "boş çıktı").strip()
            return CalismaSonucu(False, hata=hata[:2000], limit_doldu=_limit_mi(p.stderr), sure_sn=sure)
        metin = str(d.get("response") or "")
        if d.get("status") != "SUCCESS":
            hata = f"{d.get('status')}: {d.get('error') or metin}"
            return CalismaSonucu(False, metin, hata=hata[:2000], limit_doldu=_limit_mi(p.stderr, str(d.get("error") or "")), sure_sn=sure)
        yapisal = _json_bul(metin) if sema is not None else None
        return CalismaSonucu(True, metin, yapisal, sure_sn=sure, kullanim=dict(d.get("usage") or {}))


def kota_coz(metin: str) -> dict[str, float] | None:
    """`agy usage` satırları: <grup>\\t<pencere>\\t<yüzde>%\\t<sıfırlanma>.

    Dönüş: grup -> en düşük kalan yüzde (haftalık ve 5 saatlikten küçüğü).
    """
    sonuc: dict[str, float] = {}
    for satir in metin.splitlines():
        parca = [x.strip() for x in satir.split("\t")]
        if len(parca) < 3 or not parca[2].endswith("%"):
            continue
        try:
            yuzde = float(parca[2].rstrip("%"))
        except ValueError:
            continue
        sonuc[parca[0]] = min(yuzde, sonuc.get(parca[0], 100.0))
    return sonuc or None


def agy_kota_grubu(model: str) -> str:
    return "Gemini Models" if model.startswith("gemini") or not model else "Claude and GPT models"


class CodexAdaptor:
    """OpenAI Codex CLI. Bu makinede kurulu olmadığı için henüz test edilmedi."""

    ad = "codex"
    destekleniyor = False

    def __init__(self, ikili: str | None = None):
        self._ikili = ikili or shutil.which("codex")

    def durum(self, test_et: bool = False) -> Durum:
        if not self._ikili:
            return Durum(False, None, "codex CLI bulunamadı")
        return Durum(True, None, "kurulu, ama adaptör henüz test edilmedi")

    def kota(self):
        return None

    def calistir(self, prompt, model, calisma_klasoru, salt_okunur=True, sema=None, zaman_asimi_sn=900):
        return CalismaSonucu(False, hata="Codex adaptörü henüz desteklenmiyor (test edilmedi).")


def varsayilan_adaptorler() -> dict[str, Adaptor]:
    return {"claude": ClaudeAdaptor(), "agy": AntigravityAdaptor(), "codex": CodexAdaptor()}
