"""Budapesti uszodák és fürdők piacfigyelője.

Naponta letölti a figyelt honlapokat és a releváns aloldalakat (árak, akciók,
szolgáltatások, nyitvatartás), összeveti az előző állapottal, és a változásokat
eseményként rögzíti. Kimenet: HIREK.md, ALLAPOT.md, docs/index.html és
(GitHubon) feladatkártyák (issue).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import io
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
from pathlib import Path
from zoneinfo import ZoneInfo

BP = ZoneInfo("Europe/Budapest")

import requests
import yaml
from bs4 import BeautifulSoup

ROOT = Path(os.environ.get("FIGYELO_GYOKER", Path(__file__).resolve().parent.parent))
CFG_PATH = ROOT / "config" / "forrasok.yaml"
DATA = ROOT / "adatok"
SNAP = DATA / "pillanatkepek"
EVENTS_PATH = DATA / "esemenyek.json"
STATUS_PATH = DATA / "allapot.json"

KAT_NEVEK = {
    "ar": "Ár",
    "akcio": "Akció, hír",
    "szolgaltatas": "Szolgáltatás",
    "nyitvatartas": "Nyitvatartás",
    "uj_oldal": "Új oldal",
    "egyeb": "Egyéb változás",
}

# Ékezet nélküli, kisbetűs kulcsszavak; a sorrend a prioritás.
KULCSSZAVAK = {
    "ar": ["arak", "arlista", "jegyar", "jegy", "belep", "berlet", "dij", "tarifa", "price", "ticket"],
    "akcio": ["akcio", "kedvezm", "ajanlat", "hirek", "hir", "aktualis", "ujdonsag", "news", "offer"],
    "nyitvatartas": ["nyitva", "nyitvatart", "zarva", "opening", "hours"],
    "szolgaltatas": ["szolgaltat", "tanfolyam", "oktatas", "uszasoktat", "program", "wellness",
                     "szauna", "fitness", "edzes", "tabor", "babauszas"],
}

AR_MINTA = re.compile(r"(\d{1,3}(?:[ .\u00a0]\d{3})+|\d{3,6})\s?(?:Ft|HUF|forint)", re.IGNORECASE)
FAJL_KIZAR = re.compile(r"\.(jpg|jpeg|png|gif|webp|svg|zip|docx?|xlsx?|mp4|mp3)(\?|$)", re.IGNORECASE)


def normal(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def kategoria(szoveg: str) -> str | None:
    n = normal(szoveg)
    for kat, szavak in KULCSSZAVAK.items():
        if any(sz in n for sz in szavak):
            return kat
    return None


def host(url: str) -> str:
    h = urllib.parse.urlparse(url).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def mai_nap() -> str:
    return dt.datetime.now(BP).strftime("%Y-%m-%d")


def most() -> str:
    return dt.datetime.now(BP).strftime("%Y-%m-%d %H:%M")


def betolt_json(p: Path, alap):
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return alap


def ment_json(p: Path, adat) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(adat, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- letöltés

class Letolto:
    def __init__(self, beall: dict):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = beall.get("user_agent", "Uszoda-Piacfigyelo/1.0")
        self.s.headers["Accept-Language"] = "hu-HU,hu;q=0.9"
        self.kesleltetes = float(beall.get("kesleltetes_mp", 1.5))
        self.idotullepes = float(beall.get("idotullepes_mp", 25))

    def get(self, url: str) -> requests.Response:
        time.sleep(self.kesleltetes)
        if url.startswith("file://"):  # helyi teszthez
            r = requests.models.Response()
            p = Path(urllib.parse.urlparse(url).path)
            r._content = p.read_bytes()
            r.status_code = 200
            r.url = url
            r.encoding = "utf-8"
            r.headers["Content-Type"] = "application/pdf" if p.suffix == ".pdf" else "text/html"
            return r
        r = self.s.get(url, timeout=self.idotullepes, allow_redirects=True)
        r.raise_for_status()
        if not r.encoding or r.encoding.lower() == "iso-8859-1":
            r.encoding = r.apparent_encoding
        return r


def pdf_szoveg(tartalom: bytes) -> list[str]:
    try:
        from pypdf import PdfReader
    except ImportError:
        return [f"PDF ujjlenyomat: {hashlib.sha1(tartalom).hexdigest()}"]
    olvaso = PdfReader(io.BytesIO(tartalom))
    sorok = []
    for lap in olvaso.pages:
        sorok.extend((lap.extract_text() or "").splitlines())
    return sorok


def tisztit(sorok: list[str], kizar: list[re.Pattern]) -> list[str]:
    ki, elozo = [], None
    for s in sorok:
        s = re.sub(r"\s+", " ", s).strip()
        if len(s) < 3 or s == elozo:
            continue
        if any(m.search(s) for m in kizar):
            continue
        ki.append(s)
        elozo = s
    return ki


def html_sorok(soup: BeautifulSoup) -> list[str]:
    for t in soup(["script", "style", "noscript", "svg", "iframe", "nav", "footer", "form"]):
        t.decompose()
    for t in soup.select("[class*=cookie], [id*=cookie], [class*=consent], [id*=consent]"):
        t.decompose()
    torzs = soup.find("main") or soup.body or soup
    return torzs.get_text("\n").splitlines()


# ---------------------------------------------------------------- felderítés

def felderit(alap_url: str, soup: BeautifulSoup, max_db: int) -> dict[str, dict]:
    """Az azonos domainen lévő, kulcsszó alapján releváns aloldalak."""
    talalt: dict[str, dict] = {}
    alap_host = host(alap_url)
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        url = urllib.parse.urljoin(alap_url, href).split("#")[0]
        if not url.startswith(("http", "file")) or FAJL_KIZAR.search(url):
            continue
        if not url.startswith("file") and host(url) != alap_host:
            continue
        if url.rstrip("/") == alap_url.rstrip("/"):
            continue
        cim = re.sub(r"\s+", " ", a.get_text(" ")).strip()[:80]
        kat = kategoria(cim) or kategoria(urllib.parse.urlparse(url).path)
        if kat and url not in talalt:
            talalt[url] = {"kategoria": kat, "cim": cim or url}
    prio = list(KULCSSZAVAK)
    rendezett = sorted(talalt.items(), key=lambda kv: prio.index(kv[1]["kategoria"]))
    return dict(rendezett[:max_db])


# ---------------------------------------------------------------- összevetés

def arak(sorok: list[str]) -> set[str]:
    return {s for s in sorok if AR_MINTA.search(s)}


def osszevet(regi: list[str], uj: list[str]) -> tuple[list[str], list[str]]:
    rs, us = set(regi), set(uj)
    hozza = [s for s in uj if s not in rs]
    elvesz = [s for s in regi if s not in us]
    return hozza, elvesz


def esemeny_kategoria(oldal_kat: str, hozza: list[str], elvesz: list[str]) -> str:
    valtozott = hozza + elvesz
    if arak(valtozott):
        return "ar"
    if oldal_kat in KAT_NEVEK and oldal_kat not in ("egyeb", "uj_oldal"):
        return oldal_kat
    kat = kategoria(" ".join(hozza))
    return kat or "egyeb"


def snap_fajl(forras_id: str, url: str) -> Path:
    return SNAP / f"{forras_id}_{hashlib.sha1(url.encode()).hexdigest()[:10]}.txt"


# ---------------------------------------------------------------- futás

def oldal_feldolgoz(let, forras, url, meta, kizar, allapot_oldalak, esemenyek, nap):
    r = let.get(url)
    if "pdf" in r.headers.get("Content-Type", "") or url.lower().endswith(".pdf"):
        sorok, soup = pdf_szoveg(r.content), None
    else:
        soup = BeautifulSoup(r.text, "html.parser")
        sorok = html_sorok(BeautifulSoup(r.text, "html.parser"))
    sorok = tisztit(sorok, kizar)
    fajl = snap_fajl(forras["id"], url)
    if fajl.exists():
        regi = fajl.read_text(encoding="utf-8").splitlines()
        hozza, elvesz = osszevet(regi, sorok)
        min_sor = int(forras.get("min_valtozott_sor", 1))
        if len(hozza) + len(elvesz) >= min_sor and sorok:
            kat = esemeny_kategoria(meta["kategoria"], hozza, elvesz)
            esemenyek.append({
                "datum": nap, "forras": forras["id"], "nev": forras["nev"],
                "kerulet": forras.get("kerulet", ""), "kategoria": kat,
                "oldal": meta["cim"], "url": url,
                "uj_sorok": hozza[:15], "torolt_sorok": elvesz[:15],
                "uj_arak": sorted(arak(hozza))[:10], "torolt_arak": sorted(arak(elvesz))[:10],
            })
    fajl.parent.mkdir(parents=True, exist_ok=True)
    fajl.write_text("\n".join(sorok), encoding="utf-8")
    allapot_oldalak[url] = {"kategoria": meta["kategoria"], "cim": meta["cim"], "utolso_siker": most()}
    return soup


def forras_feldolgoz(let, forras, beall, kizar, allapot, esemenyek, nap):
    st = allapot.setdefault(forras["id"], {"oldalak": {}})
    st.update({"nev": forras["nev"], "kerulet": forras.get("kerulet", ""), "honlap": forras.get("honlap") or ""})
    if not forras.get("honlap"):
        st["hiba"] = "Nincs megadva honlap"
        return
    korabbi = set(st.get("oldalak", {}))
    elso_futas = not korabbi
    uj_oldalak: dict[str, dict] = {}
    hibak = []
    try:
        soup = oldal_feldolgoz(let, forras, forras["honlap"], {"kategoria": "egyeb", "cim": "Nyitóoldal"},
                               kizar, uj_oldalak, esemenyek, nap)
    except Exception as e:  # noqa: BLE001
        st["hiba"] = f"Nyitóoldal nem érhető el: {e.__class__.__name__}: {str(e)[:120]}"
        st["utolso_probalkozas"] = most()
        return
    aloldalak = {}
    if soup is not None:
        aloldalak = felderit(forras["honlap"], soup, int(forras.get("max_aloldal", beall.get("max_aloldal", 6))))
    for url in forras.get("oldalak", []) or []:
        aloldalak.setdefault(url, {"kategoria": kategoria(url) or "egyeb", "cim": url})
    for url, meta in aloldalak.items():
        if not elso_futas and url not in korabbi:
            esemenyek.append({
                "datum": nap, "forras": forras["id"], "nev": forras["nev"],
                "kerulet": forras.get("kerulet", ""), "kategoria": "uj_oldal",
                "oldal": meta["cim"], "url": url, "uj_sorok": [f"Új aloldal jelent meg ({KAT_NEVEK[meta['kategoria']]})"],
                "torolt_sorok": [], "uj_arak": [], "torolt_arak": [],
            })
        try:
            oldal_feldolgoz(let, forras, url, meta, kizar, uj_oldalak, esemenyek, nap)
        except Exception as e:  # noqa: BLE001
            hibak.append(f"{meta['cim']}: {e.__class__.__name__}")
    st["oldalak"] = uj_oldalak
    st["hiba"] = "; ".join(hibak)[:300]
    st["utolso_probalkozas"] = most()


# ---------------------------------------------------------------- kimenetek

def esemeny_md(e: dict) -> str:
    fej = f"- **[{KAT_NEVEK.get(e['kategoria'], e['kategoria'])}] {e['nev']}** ({e['kerulet']}): " \
          f"[{e['oldal']}]({e['url']})"
    reszlet = []
    if e.get("uj_arak") or e.get("torolt_arak"):
        reszlet += [f"Új ár: {s}" for s in e["uj_arak"]] + [f"Megszűnt ár: {s}" for s in e["torolt_arak"]]
    arsor = set(e.get("uj_arak", [])) | set(e.get("torolt_arak", []))
    reszlet += [f"+ {s}" for s in e["uj_sorok"][:8] if s not in arsor]
    reszlet += [f"- {s}" for s in e["torolt_sorok"][:8] if s not in arsor]
    if not reszlet:
        return fej
    belso = "<br>".join(html.escape(s) for s in reszlet)
    return f"{fej}\n  <details><summary>Részletek</summary>{belso}</details>"


def hirek_md(esemenyek: list[dict], napok: int) -> str:
    hatar = (dt.date.today() - dt.timedelta(days=napok)).isoformat()
    friss = [e for e in esemenyek if e["datum"] >= hatar]
    ki = ["# Budapesti uszodák és fürdők: hírfal", "",
          f"Utolsó frissítés: {most()}. Az elmúlt {napok} nap változásai, a legfrissebb elöl.",
          "A teljes, kereshető nézet: `docs/index.html`, a források állapota: [ALLAPOT.md](ALLAPOT.md).", ""]
    if not friss:
        ki.append("_Nincs rögzített változás ebben az időszakban._")
    napi: dict[str, list] = {}
    for e in friss:
        napi.setdefault(e["datum"], []).append(e)
    for nap in sorted(napi, reverse=True):
        ki += ["", f"## {nap}", ""] + [esemeny_md(e) for e in napi[nap]]
    return "\n".join(ki) + "\n"


def allapot_md(allapot: dict, forrasok: list[dict]) -> str:
    ki = ["# Források állapota", "", f"Utolsó futás: {most()}", "",
          "| Létesítmény | Kerület | Honlap | Figyelt oldalak | Utolsó sikeres letöltés | Hiba |",
          "|---|---|---|---|---|---|"]
    for f in forrasok:
        st = allapot.get(f["id"], {})
        oldalak = st.get("oldalak", {})
        siker = max((o.get("utolso_siker", "") for o in oldalak.values()), default="")
        honlap = f"[link]({f['honlap']})" if f.get("honlap") else "nincs megadva"
        ki.append(f"| {f['nev']} | {f.get('kerulet', '')} | {honlap} | {len(oldalak)} | {siker} | "
                  f"{(st.get('hiba') or '').replace('|', '/')} |")
    return "\n".join(ki) + "\n"


HTML_SABLON = """<!DOCTYPE html>
<html lang="hu"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Uszoda piacfigyelő</title>
<style>
body{font-family:Arial,Helvetica,sans-serif;margin:0;background:#f4f7fb;color:#1c2b3a}
header{background:#0b4f8a;color:#fff;padding:18px 24px}
header h1{margin:0;font-size:22px}header p{margin:4px 0 0;opacity:.85;font-size:13px}
.szuro{display:flex;flex-wrap:wrap;gap:8px;padding:14px 24px;background:#fff;border-bottom:1px solid #dde5ee;position:sticky;top:0}
.szuro input,.szuro select{padding:7px 10px;border:1px solid #c4d1de;border-radius:6px;font:inherit}
main{max-width:980px;margin:0 auto;padding:16px 24px 40px}
h2{font-size:15px;color:#0b4f8a;margin:22px 0 8px;border-bottom:1px solid #dde5ee;padding-bottom:4px}
.k{background:#fff;border:1px solid #dde5ee;border-radius:8px;padding:10px 14px;margin:8px 0}
.c{display:inline-block;font-size:12px;padding:2px 8px;border-radius:10px;background:#e3eefa;color:#0b4f8a;margin-right:6px}
.c.ar{background:#fde8e1;color:#a33b16}.c.akcio{background:#e6f5e9;color:#256b35}.c.uj_oldal{background:#f1e8fb;color:#6a3aa0}
.k a{color:#0b4f8a}.r{font-size:13px;color:#4a5a6a;margin-top:6px;white-space:pre-wrap}
.ures{color:#6a7a8a;font-style:italic}
</style></head><body>
<header><h1>Budapesti uszodák és fürdők: piacfigyelő</h1><p>Frissítve: __FRISS__</p></header>
<div class="szuro"><input id="q" placeholder="Keresés (név, szöveg)"><select id="kat"><option value="">Minden kategória</option>__OPCIOK__</select>
<select id="ker"><option value="">Minden kerület</option>__KERULETEK__</select></div>
<main id="lista"></main>
<script>
const E=__ADAT__;const N=__NEVEK__;
function esc(s){return String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function rajz(){const q=document.getElementById('q').value.toLowerCase(),k=document.getElementById('kat').value,ke=document.getElementById('ker').value;
let h='',nap='';const L=E.filter(e=>(!k||e.kategoria===k)&&(!ke||e.kerulet===ke)&&(!q||JSON.stringify(e).toLowerCase().includes(q)));
if(!L.length)h='<p class="ures">Nincs a szűrésnek megfelelő változás.</p>';
for(const e of L){if(e.datum!==nap){nap=e.datum;h+='<h2>'+nap+'</h2>'}
const r=[...e.uj_arak.map(s=>'Új ár: '+s),...e.torolt_arak.map(s=>'Megszűnt ár: '+s),...e.uj_sorok.slice(0,8).filter(s=>!e.uj_arak.includes(s)).map(s=>'+ '+s),...e.torolt_sorok.slice(0,8).filter(s=>!e.torolt_arak.includes(s)).map(s=>'- '+s)];
h+='<div class="k"><span class="c '+e.kategoria+'">'+esc(N[e.kategoria]||e.kategoria)+'</span><b>'+esc(e.nev)+'</b> ('+esc(e.kerulet)+') · <a href="'+esc(e.url)+'" target="_blank">'+esc(e.oldal)+'</a>'+(r.length?'<div class="r">'+esc(r.join('\\n'))+'</div>':'')+'</div>'}
document.getElementById('lista').innerHTML=h}
['q','kat','ker'].forEach(i=>document.getElementById(i).addEventListener('input',rajz));rajz();
</script></body></html>
"""


def index_html(esemenyek: list[dict], napok: int) -> str:
    hatar = (dt.date.today() - dt.timedelta(days=napok)).isoformat()
    friss = sorted([e for e in esemenyek if e["datum"] >= hatar], key=lambda e: e["datum"], reverse=True)
    keruletek = sorted({e["kerulet"] for e in friss if e["kerulet"]})
    return (HTML_SABLON
            .replace("__FRISS__", most())
            .replace("__OPCIOK__", "".join(f'<option value="{k}">{v}</option>' for k, v in KAT_NEVEK.items()))
            .replace("__KERULETEK__", "".join(f'<option>{html.escape(k)}</option>' for k in keruletek))
            .replace("__ADAT__", json.dumps(friss, ensure_ascii=False).replace("</", "<\\/"))
            .replace("__NEVEK__", json.dumps(KAT_NEVEK, ensure_ascii=False)))


# ---------------------------------------------------------------- GitHub feladatkártyák

def issue_letrehoz(uj_esemenyek: list[dict], beall: dict) -> None:
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (token and repo and beall.get("github_feladatkartya", True)):
        return
    fej = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    api = f"https://api.github.com/repos/{repo}"
    szinek = {"ar": "d93f0b", "akcio": "0e8a16", "szolgaltatas": "1d76db", "nyitvatartas": "fbca04",
              "uj_oldal": "5319e7", "egyeb": "bfdadc"}
    for kat, szin in szinek.items():
        requests.post(f"{api}/labels", headers=fej, json={"name": KAT_NEVEK[kat], "color": szin}, timeout=20)
    max_db = int(beall.get("max_feladatkartya_futasonkent", 15))
    for e in uj_esemenyek[:max_db]:
        torzs = esemeny_md(e).replace("<br>", "\n").replace("<details><summary>Részletek</summary>", "\n\n") \
            .replace("</details>", "")
        cim = f"[{KAT_NEVEK.get(e['kategoria'])}] {e['nev']} ({e['kerulet']}): {e['oldal']}"[:200]
        requests.post(f"{api}/issues", headers=fej, timeout=20,
                      json={"title": cim, "body": torzs, "labels": [KAT_NEVEK.get(e["kategoria"], "Egyéb változás")]})
    if len(uj_esemenyek) > max_db:
        print(f"{len(uj_esemenyek) - max_db} további esemény csak a hírfalon szerepel.")


# ---------------------------------------------------------------- belépési pont

def main() -> int:
    cfg = yaml.safe_load(CFG_PATH.read_text(encoding="utf-8"))
    beall = cfg.get("beallitasok", {}) or {}
    forrasok = [f for f in cfg.get("forrasok", []) if f.get("aktiv", True)]
    csak = os.environ.get("CSAK_FORRAS")  # pl. CSAK_FORRAS=kispest egy forrás teszteléséhez
    if csak:
        forrasok = [f for f in forrasok if f["id"] == csak]
    kizar = [re.compile(m, re.IGNORECASE) for m in beall.get("kizart_sorok", [])]
    let = Letolto(beall)
    allapot = betolt_json(STATUS_PATH, {})
    esemenyek = betolt_json(EVENTS_PATH, [])
    nap = mai_nap()
    uj: list[dict] = []
    for i, f in enumerate(forrasok, 1):
        print(f"[{i}/{len(forrasok)}] {f['nev']}", flush=True)
        fkizar = kizar + [re.compile(m, re.IGNORECASE) for m in f.get("kizart_sorok", [])]
        forras_feldolgoz(let, f, beall, fkizar, allapot, uj, nap)
    esemenyek.extend(uj)
    ment_json(EVENTS_PATH, esemenyek)
    ment_json(STATUS_PATH, allapot)
    napok = int(beall.get("hirfal_napok", 60))
    (ROOT / "HIREK.md").write_text(hirek_md(esemenyek, napok), encoding="utf-8")
    (ROOT / "ALLAPOT.md").write_text(allapot_md(allapot, cfg.get("forrasok", [])), encoding="utf-8")
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "index.html").write_text(index_html(esemenyek, napok), encoding="utf-8")
    issue_letrehoz(uj, beall)
    print(f"Kész: {len(uj)} új esemény.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
