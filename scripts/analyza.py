#!/usr/bin/env python3
"""Analýza: která srážkoměrná stanice nejlépe vysvětluje vzestupy hladiny v Hořovicích.

Postup (vše po hodinách):
- X(t)  = úhrn srážek stanice za 12 h končících v čase t
- Y_L(t)= změna hladiny H(t+L) - H(t-12h), pro zpoždění L = 0..48 h
- pro každou stanici korelace corr(X, Y_L) pro každé L; nejvyšší hodnota
  udává sílu vztahu a L dobu odezvy potoka. Směrnice regrese Y na X
  při nejlepším L udává, o kolik cm hladina typicky stoupne na 1 mm srážek.
- Kvůli férovosti se korelace počítá i na společném období všech stanic.
- Navíc seznam srážkových epizod (≥ 5 mm za 24 h na kterékoli stanici)
  a největší vzestup hladiny do 48 h po nich.

Výstup: docs/data/analyza.json
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import warnings
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
WINDOW = 12
warnings.filterwarnings("ignore", category=RuntimeWarning)  # nanmax přes úseky bez dat
MAX_LAG = 48
STATIONS = {
    "P1HVOZ01": {"nazev": "Hvozdec-Mrtník", "oficialni": True},
    "L2STRA01": {"nazev": "Strašice", "oficialni": True},
    "IZAJEO6": {"nazev": "Zaječov (WU)", "oficialni": False},
    "ISTRAI39": {"nazev": "Strašice (WU)", "oficialni": False},
}


def read(name: str) -> list[dict]:
    p = DATA / name
    if not p.exists():
        return []
    with p.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def hour(s: str) -> int:
    t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    return int(t.timestamp() // 3600)


def load():
    lv: dict[int, list[float]] = {}
    for r in read("horovice.csv"):
        if r["hladina_cm"]:
            # 10min hodnoty → průměr za hodinu končící v čase h
            h = hour(r["cas_utc"]) + 1
            lv.setdefault(h, []).append(float(r["hladina_cm"]))
    level = {h: sum(v) / len(v) for h, v in lv.items()}
    rain: dict[str, dict[int, float]] = {s: {} for s in STATIONS}
    for name in ("srazky.csv", "srazky_wu.csv"):
        for r in read(name):
            if r["stanice"] in rain and r["srazka_mm"] != "":
                rain[r["stanice"]][hour(r["cas_utc"])] = float(r["srazka_mm"])
    return level, rain


def series(level, rain):
    hs = list(level) + [h for d in rain.values() for h in d]
    h0, h1 = min(hs), max(hs)
    n = h1 - h0 + 1
    H = np.full(n, np.nan)
    for h, v in level.items():
        H[h - h0] = v
    R = {}
    for s, d in rain.items():
        a = np.full(n, np.nan)
        for h, v in d.items():
            a[h - h0] = v
        R[s] = a
    return h0, H, R


def rolling_sum(a: np.ndarray, w: int) -> np.ndarray:
    out = np.full_like(a, np.nan)
    for i in range(w - 1, len(a)):
        seg = a[i - w + 1:i + 1]
        if not np.isnan(seg).any():
            out[i] = seg.sum()
    return out


def lag_stats(X: np.ndarray, H: np.ndarray, mask: np.ndarray | None = None):
    corrs, slopes, ns = [], [], []
    for L in range(MAX_LAG + 1):
        # změna hladiny od začátku srážkového okna (t - WINDOW) do t + L
        Y = np.full_like(H, np.nan)
        Y[WINDOW:len(H) - L] = H[WINDOW + L:] - H[:len(H) - L - WINDOW]
        ok = ~np.isnan(X) & ~np.isnan(Y)
        if mask is not None:
            ok &= mask
        n = int(ok.sum())
        if n < 72 or np.std(X[ok]) == 0 or np.std(Y[ok]) == 0:
            corrs.append(None); slopes.append(None); ns.append(n)
            continue
        c = float(np.corrcoef(X[ok], Y[ok])[0, 1])
        b = float(np.polyfit(X[ok], Y[ok], 1)[0])
        corrs.append(round(c, 3)); slopes.append(round(b, 3)); ns.append(n)
    valid = [(c, L) for L, c in enumerate(corrs) if c is not None]
    if not valid:
        return None
    c, L = max(valid)
    return {"korelace_max": c, "zpozdeni_h": L, "cm_na_mm": slopes[L], "n_hodin": ns[L], "korelace_dle_zpozdeni": corrs}


def main() -> None:
    level, rain = load()
    if not level:
        return
    h0, H, R = series(level, rain)
    X = {s: rolling_sum(a, WINDOW) for s, a in R.items()}
    have = [s for s in STATIONS if (~np.isnan(X[s])).sum() > 72]
    common = np.ones_like(H, dtype=bool)
    for s in have:
        common &= ~np.isnan(X[s])

    stanice = []
    for s in have:
        a = R[s]
        st = {"id": s, **STATIONS[s],
              "od": dt.datetime.fromtimestamp((h0 + int(np.argmax(~np.isnan(a)))) * 3600, dt.timezone.utc).strftime("%Y-%m-%d"),
              "uhrn_celkem_mm": round(float(np.nansum(a)), 1),
              "cele_obdobi": lag_stats(X[s], H),
              "spolecne_obdobi": lag_stats(X[s], H, common) if len(have) > 1 else None}
        stanice.append(st)

    def score(st):
        v = st["spolecne_obdobi"] or st["cele_obdobi"]
        return v["korelace_max"] if v else -1
    stanice.sort(key=score, reverse=True)

    # srážkové epizody
    R24 = {s: rolling_sum(R[s], 24) for s in have}
    any24 = np.nanmax(np.vstack([R24[s] for s in have]), axis=0) if have else np.array([])
    epizody, i = [], 0
    while i < len(any24):
        if not np.isnan(any24[i]) and any24[i] >= 5:
            j = i
            while j + 1 < len(any24) and j - i < 24 and not np.isnan(any24[j + 1]) and any24[j + 1] >= any24[j]:
                j += 1  # vrchol 24h úhrnu
            base = H[max(0, j - 24):j + 1]
            after = H[j:j + MAX_LAG + 1]
            if not np.isnan(base).all() and not np.isnan(after).all():
                b0 = float(np.nanmin(base))
                k = int(np.nanargmax(after))
                epizody.append({
                    "konec_srazek": dt.datetime.fromtimestamp((h0 + j) * 3600, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "srazky_24h_mm": {s: (None if np.isnan(R24[s][j]) else round(float(R24[s][j]), 1)) for s in have},
                    "hladina_pred_cm": round(b0, 1),
                    "hladina_max_cm": round(float(after[k]), 1),
                    "vzestup_cm": round(float(after[k]) - b0, 1),
                    "doba_do_vrcholu_h": k,
                })
            i = j + 24
        else:
            i += 1

    out = {
        "vygenerovano": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "metoda": f"Korelace úhrnu srážek za {WINDOW} h se změnou hladiny od začátku okna do L hodin po jeho konci (L = 0–{MAX_LAG} h), hodinová data.",
        "stanice": stanice,
        "epizody": epizody[-40:],
    }
    (DATA / "analyza.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for st in stanice:
        v = st["spolecne_obdobi"] or st["cele_obdobi"]
        print(f"{st['nazev']:20s} r={v['korelace_max']:.2f} zpoždění {v['zpozdeni_h']} h, {v['cm_na_mm']} cm/mm")
    print(f"Epizod: {len(epizody)}")


if __name__ == "__main__":
    main()
