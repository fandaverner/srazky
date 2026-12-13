#!/usr/bin/env python3
"""Historie předpovědí a jejich porovnání se skutečností.

1) Každou aktuální předpověď (docs/data/predpoved.json) připíše do
   docs/data/predpoved_historie.csv (jeden řádek na horizont 24h/48h/3d/7d).
2) U předpovědí, jejichž období už skončilo, dopočítá naměřenou skutečnost:
   - srážky = průměr hodinových úhrnů Hvozdec-Mrtník a Strašice (ČHMÚ) v okně (od, do]
   - hladina = naměřená hladina v Hořovicích v čase odhadu
   a uloží docs/data/overeni.json (řádky + souhrnné chyby po horizontech).

    python scripts/overeni.py                 # běžný běh
    python scripts/overeni.py --z-historie    # jednorázově doplnit z git historie predpoved.json
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
HIST = DATA / "predpoved_historie.csv"
OUT = DATA / "overeni.json"
CURVES = DATA / "predpoved_historie_hladina.csv"  # celé křivky odhadu hladiny (po 3 h)
CURVE_FIELDS = ["vytvoreno", "cas", "median", "p10", "p90"]
HORIZONS = {"24h": 24, "48h": 48, "3d": 72, "7d": 168}
RAIN = ["P1HVOZ01", "L2STRA01"]
FIELDS = ["vytvoreno", "horizont", "od", "do", "srazky_median", "srazky_p10", "srazky_p90",
          "hladina_start", "hladina_cas", "hladina_median", "hladina_p10", "hladina_p90"]


def ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rows_from_forecast(fc: dict) -> list[dict]:
    created = ts(fc["vygenerovano"])
    od = created.replace(minute=0, second=0, microsecond=0)  # okno srážek = (celá hodina vytvoření, +H]
    out = []
    for k, h in HORIZONS.items():
        r, lv = fc["srazky"].get(k), fc["hladina"].get(k)
        if not r or not lv:
            continue
        out.append({"vytvoreno": fc["vygenerovano"], "horizont": k, "od": iso(od), "do": iso(od + dt.timedelta(hours=h)),
                    "srazky_median": r["median"], "srazky_p10": r["p10"], "srazky_p90": r["p90"],
                    "hladina_start": fc["start"]["hladina_cm"], "hladina_cas": lv["cas"],
                    "hladina_median": lv["median"], "hladina_p10": lv["p10"], "hladina_p90": lv["p90"]})
    return out


def curve_rows(fc: dict) -> list[dict]:
    h = fc["hodinove"]
    return [{"vytvoreno": fc["vygenerovano"], "cas": t, "median": h["hladina_median"][i], "p10": h["hladina_p10"][i],
             "p90": h["hladina_p90"][i]} for i, t in enumerate(h["cas"]) if i % 3 == 2]


def update_curves(fcs: list[dict]) -> None:
    rows = {}
    if CURVES.exists():
        with CURVES.open(encoding="utf-8") as f:
            rows = {(r["vytvoreno"], r["cas"]): r for r in csv.DictReader(f)}
    for fc in fcs:
        for r in curve_rows(fc):
            rows.setdefault((r["vytvoreno"], r["cas"]), r)
    with CURVES.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CURVE_FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows[k] for k in sorted(rows))


def load_hist() -> dict[tuple[str, str], dict]:
    if not HIST.exists():
        return {}
    with HIST.open(encoding="utf-8") as f:
        return {(r["vytvoreno"], r["horizont"]): r for r in csv.DictReader(f)}


def save_hist(rows: dict) -> None:
    with HIST.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows[k] for k in sorted(rows))


def from_git() -> list[dict]:
    """-> seznam celých předpovědí (JSON) z git historie."""
    log = subprocess.run(["git", "log", "--format=%H", "--", "docs/data/predpoved.json"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout.split()
    out = []
    for c in log:
        try:
            fc = json.loads(subprocess.run(["git", "show", f"{c}:docs/data/predpoved.json"], cwd=ROOT,
                                           capture_output=True, text=True, check=True).stdout)
            fc["hladina"]  # kontrola formátu
            out.append(fc)
        except (subprocess.CalledProcessError, json.JSONDecodeError, KeyError):
            pass
    return out


def observed():
    rain: dict[str, dict[dt.datetime, float]] = defaultdict(dict)
    with (DATA / "srazky.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["stanice"] in RAIN and r["srazka_mm"] != "":
                rain[r["stanice"]][ts(r["cas_utc"])] = float(r["srazka_mm"])
    level: dict[dt.datetime, float] = {}
    with (DATA / "horovice.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["hladina_cm"]:
                level[ts(r["cas_utc"])] = float(r["hladina_cm"])
    return rain, level


def evaluate(hist: dict) -> dict:
    rain, level = observed()
    last_rain = min(max(rain[s]) for s in RAIN if rain[s])
    rows, stats = [], {k: {"srazky": [], "hladina": []} for k in HORIZONS}
    for r in sorted(hist.values(), key=lambda x: (x["vytvoreno"], HORIZONS[x["horizont"]])):
        od, do = ts(r["od"]), ts(r["do"])
        row = {**{k: r[k] for k in ("vytvoreno", "horizont", "od", "do", "hladina_cas")},
               **{k: float(r[k]) for k in FIELDS if k not in ("vytvoreno", "horizont", "od", "do", "hladina_cas")},
               "srazky_skutecnost": None, "hladina_skutecnost": None}
        if do <= last_rain:
            hours = [od + dt.timedelta(hours=i) for i in range(1, int((do - od).total_seconds() // 3600) + 1)]
            per = []
            for s in RAIN:
                vals = [rain[s].get(h) for h in hours]
                if sum(v is None for v in vals) <= len(hours) * 0.05:  # tolerovat drobné výpadky
                    per.append(sum(v for v in vals if v is not None))
            if per:
                row["srazky_skutecnost"] = round(sum(per) / len(per), 1)
        t = ts(r["hladina_cas"])
        near = [level[t + dt.timedelta(minutes=m)] for m in (0, -10, 10, -20, 20) if t + dt.timedelta(minutes=m) in level]
        if near:
            row["hladina_skutecnost"] = near[0]
        if row["srazky_skutecnost"] is not None:
            stats[r["horizont"]]["srazky"].append((row["srazky_median"], row["srazky_skutecnost"], row["srazky_p10"], row["srazky_p90"]))
        if row["hladina_skutecnost"] is not None:
            stats[r["horizont"]]["hladina"].append((row["hladina_median"], row["hladina_skutecnost"], row["hladina_p10"], row["hladina_p90"]))
        rows.append(row)

    def summ(v):
        if not v:
            return None
        err = [p - o for p, o, *_ in v]
        return {"pocet": len(v), "prumerna_chyba": round(sum(abs(e) for e in err) / len(v), 2),
                "zkresleni": round(sum(err) / len(v), 2),  # + = předpověď nadhodnocuje
                "v_rozpeti": round(sum(lo - 0.05 <= o <= hi + 0.05 for _, o, lo, hi in v) / len(v), 2)}
    return {"vygenerovano": iso(dt.datetime.now(dt.timezone.utc)),
            "souhrn": {k: {"srazky": summ(v["srazky"]), "hladina": summ(v["hladina"])} for k, v in stats.items()},
            "predpovedi": rows}


def main() -> None:
    hist = load_hist()
    fcs = from_git() if "--z-historie" in sys.argv else []
    p = DATA / "predpoved.json"
    if p.exists():
        fcs.append(json.loads(p.read_text(encoding="utf-8")))
    update_curves(fcs)
    new = [r for fc in fcs for r in rows_from_forecast(fc)]
    for r in new:
        hist.setdefault((r["vytvoreno"], r["horizont"]), r)
    if not hist:
        return
    save_hist(hist)
    out = evaluate(hist)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    n = len({r["vytvoreno"] for r in hist.values()})
    print(f"Historie: {n} předpovědí")
    for k, v in out["souhrn"].items():
        print(k, v)


if __name__ == "__main__":
    main()
