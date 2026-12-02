#!/usr/bin/env python3
"""Neoficiální srážky z amatérských stanic Weather Underground (PWS).

API klíč: použije WU_API_KEY z prostředí, pokud je nastaven; jinak si při
každém běhu přečte veřejný klíč, který používá web wunderground.com
(neoficiální cesta, může kdykoli přestat fungovat). Při chybě se WU tiše
přeskočí, aby sběr dat ČHMÚ běžel dál.

Ukládá hodinové úhrny do docs/data/srazky_wu.csv (cas_utc = konec hodiny,
stejně jako SRA1H u ČHMÚ). WU hlásí kumulativní denní úhrn `precipTotal`,
který se nuluje o místní půlnoci; hodinový úhrn je rozdíl maxim po sobě
jdoucích hodin v rámci dne.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data" / "srazky_wu.csv"
FIELDS = ["cas_utc", "stanice", "srazka_mm", "surova_mm", "kontrola"]
OFFICIAL = ROOT / "docs" / "data" / "srazky.csv"
MAX_MM_H = 30.0       # víc za hodinu je u nás téměř vyloučené → chyba čidla
SUSPECT_MM_H = 2.0    # tolik a víc, zatímco ČHMÚ v okolí ±3 h naměřil < 0,5 mm/h → chyba
STATIONS = ["IZAJEO6", "ISTRAI39"]
TZ = ZoneInfo("Europe/Prague")
API = "https://api.weather.com/v2/pws"


KEY = ""


def web_key() -> str:
    """Veřejný klíč z HTML stránky stanice ("API_KEY":"…")."""
    req = urllib.request.Request(f"https://www.wunderground.com/dashboard/pws/{STATIONS[0]}",
                                 headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) srazky-monitor/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        html = r.read().decode("utf-8", "replace")
    m = re.search(r'"API_KEY"\s*:\s*"([0-9a-f]{32})"', html)
    return m.group(1) if m else ""


def get(path: str, **params):
    params.update(format="json", units="m", numericPrecision="decimal", apiKey=KEY)
    url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "srazky-monitor/1.0"}), timeout=60) as r:
                if r.status == 204:
                    return {"observations": []}
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (204, 404):
                return {"observations": []}
            if e.code in (401, 403):
                print(f"WU: klíč odmítnut ({e.code})", file=sys.stderr)
                return None
            err = e
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            err = e
        time.sleep(2 ** attempt)
    print(f"WU: chyba {path}: {err}", file=sys.stderr)
    return None


def hourly_from_obs(obs: list[dict]) -> dict[str, float]:
    """{konec hodiny UTC ISO: mm} z pozorování jednoho či více dní."""
    # maximum kumulativního úhrnu za každou místní hodinu
    by_day: dict[dt.date, dict[dt.datetime, float]] = defaultdict(dict)
    for o in obs:
        tot = (o.get("metric") or {}).get("precipTotal")
        t = o.get("obsTimeUtc")
        if tot is None or not t:
            continue
        lt = dt.datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(TZ)
        hour_end = lt.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)
        if lt.minute == 0 and lt.second == 0:
            hour_end = lt  # přesně celá hodina patří do končící hodiny
        day = (hour_end - dt.timedelta(seconds=1)).date()
        cur = by_day[day].get(hour_end)
        by_day[day][hour_end] = tot if cur is None else max(cur, tot)
    out: dict[str, float] = {}
    for day, hours in by_day.items():
        prev = 0.0
        for he in sorted(hours):
            v = hours[he]
            inc = v - prev if v >= prev else v  # pokles = reset počítadla
            prev = v
            key = he.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            out[key] = round(max(0.0, inc), 2)
    return out


def load() -> dict[tuple[str, str], dict]:
    if not OUT.exists():
        return {}
    with OUT.open(newline="", encoding="utf-8") as f:
        return {(r["cas_utc"], r["stanice"]): r for r in csv.DictReader(f)}


def quality(rows: dict[tuple[str, str], dict]) -> int:
    """Automatická kontrola: podezřelé hodnoty vyřadí (srazka_mm prázdná, surová hodnota zůstane)."""
    off: dict[dt.datetime, float] = defaultdict(float)
    if OFFICIAL.exists():
        with OFFICIAL.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r["srazka_mm"]:
                    t = dt.datetime.fromisoformat(r["cas_utc"].replace("Z", "+00:00"))
                    off[t] = max(off[t], float(r["srazka_mm"]))
    bad = 0
    for (t, _), r in rows.items():
        raw = r.get("surova_mm") or r.get("srazka_mm") or "0"
        v = float(raw)
        r["surova_mm"] = raw
        tt = dt.datetime.fromisoformat(t.replace("Z", "+00:00"))
        near = [off.get(tt + dt.timedelta(hours=k)) for k in range(-3, 4)]
        known = [x for x in near if x is not None]
        if v > MAX_MM_H:
            r["srazka_mm"], r["kontrola"] = "", f"vyřazeno: více než {MAX_MM_H:g} mm/h"
        elif v >= SUSPECT_MM_H and known and max(known) < 0.5:
            r["srazka_mm"], r["kontrola"] = "", "vyřazeno: ČHMÚ v okolí ±3 h téměř bez srážek"
        else:
            r["srazka_mm"], r["kontrola"] = raw, "ok"
        bad += r["kontrola"] != "ok"
    return bad


def save(rows: dict[tuple[str, str], dict]) -> None:
    bad = quality(rows)
    print(f"WU: kontrola kvality vyřadila {bad} hodinových hodnot")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows[k] for k in sorted(rows))


def main() -> int:
    global KEY
    KEY = os.environ.get("WU_API_KEY", "")
    if not KEY:
        try:
            KEY = web_key()
        except Exception as e:  # noqa: BLE001
            print(f"WU: nelze načíst klíč z webu: {e}", file=sys.stderr)
    if not KEY:
        print("WU: chybí API klíč – neoficiální stanice přeskakuji.")
        return 0
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    existing = load()
    if not existing:
        days = max(days, 30)  # první běh: doplnit měsíc historie
    today = dt.datetime.now(TZ).date()
    before = len(existing)
    for st in STATIONS:
        obs: list[dict] = []
        for i in range(days, 0, -1):
            d = today - dt.timedelta(days=i)
            doc = get("history/all", stationId=st, date=f"{d:%Y%m%d}")
            if doc is None:
                return 0
            obs += doc.get("observations") or []
        doc = get("observations/all/1day", stationId=st)
        if doc:
            obs += doc.get("observations") or []
        hourly = hourly_from_obs(obs)
        # poslední (neúplnou) hodinu neukládat jako hotovou – přepíše se příště
        for t, v in hourly.items():
            existing[(t, st)] = {"cas_utc": t, "stanice": st, "srazka_mm": f"{v:g}", "surova_mm": f"{v:g}"}
        print(f"WU {st}: {len(obs)} pozorování → {len(hourly)} hodin")
    save(existing)
    print(f"WU: nových řádků {len(existing) - before}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
