#!/usr/bin/env python3
"""Stahuje data z ČHMÚ open data (https://opendata.chmi.cz) a připojuje je do CSV.

- Hladina, průtok a teplota vody: vodoměrná stanice Hořovice (Červený potok),
  objID 0-203-1-196400 (na webu ČHMÚ jako 307176), krok 10 minut.
- Hodinové srážky (SRA1H): Hvozdec, Mrtník (P1HVOZ01) a Strašice (L2STRA01).

Každé spuštění stáhne posledních několik dní, sloučí je s existujícím CSV
a odstraní duplicity (novější hodnota vyhrává), takže častější i vynechané
běhy nevadí.

Použití:
    python scripts/fetch.py               # běžný běh (poslední dny)
    python scripts/fetch.py --backfill 60 # doplní historii za 60 dní zpět
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://opendata.chmi.cz"
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"

HYDRO_ID = "0-203-1-196400"  # Hořovice, Červený potok
RAIN_STATIONS = {
    "0-203-0-11104026001": "P1HVOZ01",  # Hvozdec, Mrtník
    "0-203-0-11101013001": "L2STRA01",  # Strašice
}

HYDRO_CSV = DATA / "horovice.csv"
HYDRO_FIELDS = ["cas_utc", "hladina_cm", "prutok_m3s", "teplota_c"]
HYDRO_MAP = {"H": "hladina_cm", "Q": "prutok_m3s", "TH": "teplota_c"}

RAIN_CSV = DATA / "srazky.csv"
RAIN_FIELDS = ["cas_utc", "stanice", "srazka_mm"]


def get_json(path: str):
    """Stáhne JSON; vrátí None pro 404 (soubor zatím/už neexistuje)."""
    url = BASE + path
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "srazky-monitor/1.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            err = e
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            err = e
        time.sleep(2 ** attempt)
    print(f"CHYBA: {url}: {err}", file=sys.stderr)
    return None


# ---------- parsování ----------

def parse_hydro(doc) -> dict[str, dict]:
    """{cas: {hladina_cm, prutok_m3s, teplota_c}} z hydro JSON (now i recent)."""
    rows: dict[str, dict] = {}
    if not doc:
        return rows
    for obj in doc.get("objList", []):
        if obj.get("objID") != HYDRO_ID:
            continue
        for ts in obj.get("tsList", []):
            col = HYDRO_MAP.get(ts.get("tsConID"))
            if not col:
                continue
            for p in ts.get("tsData", []):
                if p.get("value") is None:
                    continue
                rows.setdefault(p["dt"], {})[col] = p["value"]
    return rows


def parse_rain(doc) -> dict[tuple[str, str], float]:
    """{(cas, stanice): mm} z meteo JSON (header STATION,ELEMENT,DT,VAL,...)."""
    out: dict[tuple[str, str], float] = {}
    if not doc:
        return out
    data = doc.get("data", {}).get("data", {})
    header = [h.strip() for h in data.get("header", "").split(",")]
    idx = {h: i for i, h in enumerate(header)}
    for v in data.get("values", []):
        wsi, el, t, val = v[idx["STATION"]], v[idx["ELEMENT"]], v[idx["DT"]], v[idx["VAL"]]
        if el != "SRA1H" or wsi not in RAIN_STATIONS or val is None:
            continue
        out[(t, RAIN_STATIONS[wsi])] = val
    return out


# ---------- CSV ----------

def load_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    tmp.replace(path)


def fmt(v) -> str:
    if v is None or v == "":
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def merge_hydro(new: dict[str, dict]) -> int:
    existing = {r["cas_utc"]: r for r in load_csv(HYDRO_CSV)}
    before = len(existing)
    for t, vals in new.items():
        row = existing.get(t, {"cas_utc": t})
        for k, v in vals.items():
            row[k] = fmt(v)
        existing[t] = row
    rows = [existing[k] for k in sorted(existing)]
    for r in rows:
        for f in HYDRO_FIELDS:
            r.setdefault(f, "")
    write_csv(HYDRO_CSV, HYDRO_FIELDS, rows)
    return len(existing) - before


def merge_rain(new: dict[tuple[str, str], float]) -> int:
    existing = {(r["cas_utc"], r["stanice"]): r for r in load_csv(RAIN_CSV)}
    before = len(existing)
    for (t, st), v in new.items():
        existing[(t, st)] = {"cas_utc": t, "stanice": st, "srazka_mm": fmt(v)}
    rows = [existing[k] for k in sorted(existing)]
    write_csv(RAIN_CSV, RAIN_FIELDS, rows)
    return len(existing) - before


# ---------- stahování ----------

def fetch_hydro(days: list[dt.date], today: dt.date) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    for d in days:
        if d >= today:
            continue
        doc = get_json(f"/hydrology/recent/data/{d:%Y%m%d}_{HYDRO_ID}.json")
        for t, v in parse_hydro(doc).items():
            rows.setdefault(t, {}).update(v)
    # aktuální den (průběžně aktualizovaný soubor)
    for t, v in parse_hydro(get_json(f"/hydrology/now/data/{HYDRO_ID}.json")).items():
        rows.setdefault(t, {}).update(v)
    return rows


def fetch_rain(days: list[dt.date], today: dt.date) -> dict[tuple[str, str], float]:
    out: dict[tuple[str, str], float] = {}
    months_done: set[tuple[str, str]] = set()
    for wsi in RAIN_STATIONS:
        for d in days:
            ymd = f"{d:%Y%m%d}"
            if (wsi, f"{d:%Y%m}") in months_done:
                continue  # celý měsíc už načten ze souhrnného souboru
            # 1) "now" drží zhruba poslední 3 dny
            doc = get_json(f"/meteorology/climate/now/data/1h-{wsi}-{ymd}.json")
            # 2) "recent" kořen drží denní soubory za poslední ~měsíc
            if doc is None:
                doc = get_json(f"/meteorology/climate/recent/data/1hour/1h-{wsi}-{ymd}.json")
            # 3) starší měsíce jsou v souhrnných měsíčních souborech
            if doc is None and (wsi, f"{d:%Y%m}") not in months_done:
                months_done.add((wsi, f"{d:%Y%m}"))
                doc = get_json(f"/meteorology/climate/recent/data/1hour/{d:%m}/1h-{wsi}-{d:%Y%m}.json")
            out.update(parse_rain(doc))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=3, help="kolik dní zpět stahovat (výchozí 3)")
    ap.add_argument("--backfill", type=int, default=0, help="jednorázově doplnit N dní historie")
    args = ap.parse_args()

    today = dt.datetime.now(dt.timezone.utc).date()
    backfill = args.backfill
    if not HYDRO_CSV.exists() and not backfill:
        backfill = 365  # první běh: stáhnout vše, co ČHMÚ ještě drží (~ letošní rok)
        print("První běh – doplňuji historii za 365 dní.")
    n = max(args.days, backfill)
    days = [today - dt.timedelta(days=i) for i in range(n, -1, -1)]

    hydro = fetch_hydro(days, today)
    rain = fetch_rain(days, today)
    if not hydro and not rain:
        print("Žádná data nestažena – ČHMÚ nedostupné?", file=sys.stderr)
        return 1
    added_h = merge_hydro(hydro)
    added_r = merge_rain(rain)
    print(f"Hořovice: staženo {len(hydro)} časů, nových {added_h}")
    print(f"Srážky:   staženo {len(rain)} hodnot, nových {added_r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
