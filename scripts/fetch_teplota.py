#!/usr/bin/env python3
"""Hodinová teplota vzduchu v povodí (Open-Meteo, bez klíče) → docs/data/teplota.csv.

Teplota slouží modelu hladiny k odhadu sněhu: pod bodem mrazu se srážky
ukládají jako sníh, při oblevě sníh taje a zvedá hladinu.
Minulost: Open-Meteo Historical Forecast API (archiv běhů předpovědních modelů,
blízko „analýze“), budoucnost: standardní Forecast API (7 dní).
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data" / "teplota.csv"
FC_OUT = ROOT / "docs" / "data" / "teplota_predpoved.csv"
LAT, LON = 49.80, 13.86
FIRST_DAY = dt.date(2025, 12, 1)  # stejně daleko jako historie srážek


def get(url: str):
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "srazky-monitor/1.0"}), timeout=90) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            err = e
            time.sleep(2 ** attempt)
    print(f"Teplota: chyba {url[:80]}…: {err}", file=sys.stderr)
    return None


def rows(doc) -> dict[str, float]:
    if not doc or "hourly" not in doc:
        return {}
    h = doc["hourly"]
    return {t + ":00Z": v for t, v in zip(h["time"], h["temperature_2m"]) if v is not None}


def save(path: Path, data: dict[str, float]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["cas_utc", "teplota_c"])
        for t in sorted(data):
            w.writerow([t, data[t]])


def main() -> int:
    existing: dict[str, float] = {}
    if OUT.exists():
        with OUT.open(encoding="utf-8") as f:
            existing = {r["cas_utc"]: float(r["teplota_c"]) for r in csv.DictReader(f)}
    today = dt.datetime.now(dt.timezone.utc).date()
    start = FIRST_DAY if not existing else today - dt.timedelta(days=10)
    base = f"latitude={LAT}&longitude={LON}&hourly=temperature_2m&timezone=UTC"
    past = rows(get(f"https://historical-forecast-api.open-meteo.com/v1/forecast?{base}&start_date={start}&end_date={today}"))
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    existing.update({t: v for t, v in past.items() if t <= now})
    if existing:
        save(OUT, existing)
    fc = rows(get(f"https://api.open-meteo.com/v1/forecast?{base}&forecast_days=8"))
    if fc:
        save(FC_OUT, {t: v for t, v in fc.items() if t > now})
    print(f"Teplota: {len(past)} hodin minulosti, {len(fc)} hodin předpovědi, celkem {len(existing)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
