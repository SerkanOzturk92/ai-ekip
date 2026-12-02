from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from ai_ekip.adaptorler import AntigravityAdaptor, ClaudeAdaptor, kota_coz
from ai_ekip.ayar import AyarHatasi, ayar_coz, ayar_yukle
from ai_ekip.gorev_grafigi import PlanHatasi, plan_coz
from ai_ekip.hafiza import memo_ayikla
from ai_ekip.skiller import on_bilgi_oku, skilleri_bul
from ai_ekip.yonlendirici import Yonlendirici

from .conftest import AYAR, SahteAdaptor


def _g(id, dep=(), yetenek="kod", isci="a"):
    return {"id": id, "baslik": id, "rol": "r", "yetenek": yetenek, "isci": isci,
            "bagimliliklar": list(dep), "talimat": "yap"}


# --- ayar -------------------------------------------------------------------
def test_gomulu_ayar_gecerli():
    ayar = ayar_yukle(Path(__file__).parents[1] / "ai_ekip" / "varsayilan_ekip.toml")
    assert ayar.lider == "claude-opus"
    assert "agy-gemini-high" in ayar.isciler


def test_ayar_bilinmeyen_yetenek_reddedilir():
    ham = json.loads(json.dumps(AYAR))
    ham["isci"][0]["guc"]["uçmak"] = 1
    with pytest.raises(AyarHatasi):
        ayar_coz(ham)


def test_ayar_tanimsiz_lider_reddedilir():
    ham = json.loads(json.dumps(AYAR))
    ham["lider"]["isci"] = "yok"
    with pytest.raises(AyarHatasi):
        ayar_coz(ham)


# --- görev grafiği -----------------------------------------------------------
def test_plan_katmanlari_paralel_ve_sirali():
    plan = plan_coz({"ozet": "o", "gorevler": [_g("a1"), _g("a2"), _g("b", ["a1", "a2"])]}, 5)
    assert plan.sira_katmanlari() == [["a1", "a2"], ["b"]]


@pytest.mark.parametrize("gorevler,mesaj", [
    ([_g("a", ["b"]), _g("b", ["a"])], "Döngüsel"),
    ([_g("a", ["yok"])], "tanımsız"),
    ([_g("a", ["a"])], "kendisine"),
    ([_g("a"), _g("a")], "Tekrarlanan"),
    ([], "boş"),
    ([_g("a", yetenek="dans")], "yetenek"),
    ([_g(f"g{i}") for i in range(6)], "sınır"),
])
def test_gecersiz_planlar(gorevler, mesaj):
    with pytest.raises(PlanHatasi, match=mesaj):
        plan_coz({"ozet": "", "gorevler": gorevler}, 5)


# --- yönlendirici ------------------------------------------------------------
def test_yonlendirici_puan_ve_tercih(ayar):
    yon = Yonlendirici(ayar, {"x": SahteAdaptor("x"), "y": SahteAdaptor("y")})
    assert [i.id for i in yon.sirala("analiz")] == ["b", "a", "lider"]
    sira, aciklama = yon.sec("kod", "b")
    assert [i.id for i in sira] == ["b", "a"] and "lider seçti" in aciklama


def test_yonlendirici_kurulu_olmayani_ve_kotasi_dusugu_eler(ayar):
    yon = Yonlendirici(ayar, {"x": SahteAdaptor("x", kurulu=False), "y": SahteAdaptor("y", kota={"y": 5.0})})
    assert yon.sirala("kod") == []
    assert "kota düşük" in yon.durumlar["b"].neden


def test_yonlendirici_bilinmeyen_kota_elemez(ayar):
    yon = Yonlendirici(ayar, {"x": SahteAdaptor("x", kota=None), "y": SahteAdaptor("y")})
    assert yon.durumlar["a"].kullanilabilir and yon.durumlar["a"].kota_yuzde is None


def test_disla_limit_dolan_isciyi_cikarir(ayar):
    yon = Yonlendirici(ayar, {"x": SahteAdaptor("x"), "y": SahteAdaptor("y")})
    yon.disla("a", "limit")
    assert [i.id for i in yon.sirala("kod")] == ["b", "lider"]


# --- adaptör ayrıştırma (gerçek CLI çağrılmaz) ------------------------------------
def _cp(stdout="", stderr="", rc=0):
    return subprocess.CompletedProcess([], rc, stdout, stderr)


def test_claude_adaptor_yapisal_cikti_ve_bayraklar(tmp_path):
    gorulen = {}

    def calistirici(cmd, girdi, cwd, zaman):
        gorulen.update(cmd=cmd, girdi=girdi)
        return _cp(json.dumps({"is_error": False, "result": "{}", "structured_output": {"x": 1},
                               "total_cost_usd": 0.01, "usage": {"output_tokens": 3}}))

    s = ClaudeAdaptor(calistirici, ikili="claude").calistir("merhaba", "opus", tmp_path, sema={"type": "object"})
    assert s.ok and s.yapisal == {"x": 1} and s.maliyet_usd == 0.01
    assert gorulen["girdi"] == "merhaba"  # prompt stdin'den
    assert "--tools" in gorulen["cmd"] and "Read,Glob,Grep" in gorulen["cmd"]


def test_claude_adaptor_limit_algilar(tmp_path):
    cal = lambda *a: _cp(json.dumps({"is_error": True, "result": "Usage limit reached", "api_error_status": 429}))
    s = ClaudeAdaptor(cal, ikili="claude").calistir("p", "opus", tmp_path)
    assert not s.ok and s.limit_doldu


def test_agy_adaptor_basari_ve_plan_modu(tmp_path):
    gorulen = {}

    def calistirici(cmd, girdi, cwd, zaman):
        gorulen["cmd"] = cmd
        return _cp('{"status":"SUCCESS","response":"cevap","usage":{"total_tokens":5}}')

    s = AntigravityAdaptor(calistirici, ikili="agy").calistir("p", "gemini-4-neon-high", tmp_path)
    assert s.ok and s.metin == "cevap"
    assert gorulen["cmd"][gorulen["cmd"].index("--mode") + 1] == "plan"
    assert gorulen["cmd"][-2:] == ["-p", "p"]


def test_agy_uzun_prompt_dosyaya_yazilir_ve_silinir(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_EKIP_HOME", str(tmp_path / "ev"))
    gorulen = {}

    def calistirici(cmd, girdi, cwd, zaman):
        yol = cmd[-1].split("şu dosyada: ")[1].split("\n")[0]
        gorulen["icerik"] = Path(yol).read_text(encoding="utf-8")
        gorulen["yol"] = yol
        return _cp('{"status":"SUCCESS","response":"ok"}')

    uzun = "x" * 30_000
    assert AntigravityAdaptor(calistirici, ikili="agy").calistir(uzun, "", tmp_path).ok
    assert gorulen["icerik"] == uzun and not Path(gorulen["yol"]).exists()
    assert Path(gorulen["yol"]).parent == tmp_path / "ev" / "talimatlar"  # proje klasörüne yazılmaz


def test_kota_coz():
    metin = ("Gemini Models\tWeekly Limit Remaining\t70%\t2026\n"
             "Gemini Models\tFive Hour Limit Remaining\t87%\t2026\n"
             "Claude and GPT models\tWeekly Limit Remaining\t100%\t1970\n")
    assert kota_coz(metin) == {"Gemini Models": 70.0, "Claude and GPT models": 100.0}
    assert kota_coz("anlamsız") is None


# --- memo ve skiller ------------------------------------------------------------
def test_memo_ayikla():
    metin = "Rapor...\n\n## MEMO\n- Proje Next.js 15 kullanıyor\n* API katmanı yok\nnormal satır\n"
    assert memo_ayikla(metin) == ["Proje Next.js 15 kullanıyor", "API katmanı yok"]
    assert memo_ayikla("memo yok") == []


def test_skiller_bulunur_ve_once_gelen_kazanir(tmp_path):
    for kok, aciklama in (("k1", "birinci"), ("k2", "ikinci")):
        d = tmp_path / kok / "ornek"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: ornek\ndescription: {aciklama}\n---\ngövde", encoding="utf-8")
    skiller = skilleri_bul([tmp_path / "k1", tmp_path / "k2", tmp_path / "yok"])
    assert skiller["ornek"].aciklama == "birinci"
    assert on_bilgi_oku("gövde") == {}


def test_hafiza_memo_akisi(hafiza):
    cid = hafiza.calisma_olustur("iş", None)
    mid = hafiza.memo_ekle("not", "taslak", cid)
    assert [m["icerik"] for m in hafiza.memolar("taslak", calisma=cid)] == ["not"]
    assert hafiza.memo_durum(mid, "onayli")
    assert hafiza.memolar("taslak") == [] and len(hafiza.memolar("onayli")) == 1
    assert not hafiza.memo_durum(9999, "onayli")


def test_model_metnindeki_429_limit_sayilmaz(tmp_path):
    cal = lambda *a: _cp(json.dumps({"is_error": False, "result": "HTTP 429 ve quota konularını inceledim"}))
    s = ClaudeAdaptor(cal, ikili="claude").calistir("p", "opus", tmp_path)
    assert s.ok and not s.limit_doldu


def test_eksik_ikili_oserror_hataya_donusur(tmp_path):
    def cal(*a):
        raise FileNotFoundError("yok")
    assert not ClaudeAdaptor(cal, ikili="claude").calistir("p", "", tmp_path).ok
    assert not AntigravityAdaptor(cal, ikili="agy").calistir("p", "", tmp_path).ok


def test_zaman_asiminda_surec_agaci_olur(tmp_path):
    import sys
    from ai_ekip.adaptorler import _calistir
    with pytest.raises(subprocess.TimeoutExpired):
        _calistir([sys.executable, "-c", "import time; time.sleep(30)"], None, tmp_path, 1)
