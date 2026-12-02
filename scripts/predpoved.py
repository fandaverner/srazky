#!/usr/bin/env python3
"""Předpověď srážek (ensemble Open-Meteo) a odhad vývoje hladiny v Hořovicích.

Model hladiny (nafitovaný při každém běhu na minulých datech):
    H(t) = B + Q(t)
    Q(t+1) = a * Q(t) + g * max(0, P(t+1) - ztráta)
- B   = základní hladina = percentil hladiny za posledních 7 dní (volí se při fitu)
- Q   = „rychlá“ složka nad základem, po dešti exponenciálně opadá (a)
- P   = hodinový úhrn srážek v povodí (průměr Hvozdec + Strašice)
- g   = o kolik cm hladina stoupne na 1 mm účinné srážky, ztráta = mm/h, které se vsáknou
Parametry se hledají mřížkou tak, aby co nejlépe seděly předpovědi na 12/24/48 h
v minulých deštivých obdobích (se skutečně naměřenými srážkami).

Nejistota = rozptyl předpovědi srážek mezi členy ensemblu + historická chyba modelu.

Výstup: docs/data/predpoved.json
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyza  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data" / "predpoved.json"
LAT, LON = 49.80, 13.86  # povodí Červeného potoka nad Hořovicemi (mezi Hvozdcem a Strašicemi)
MODELS = "ecmwf_ifs025,icon_seamless,gfs_seamless"
URL = (f"https://ensemble-api.open-meteo.com/v1/ensemble?latitude={LAT}&longitude={LON}"
       f"&hourly=precipitation&models={MODELS}&forecast_days=8&timezone=UTC")
RAIN_STATIONS = ["P1HVOZ01", "L2STRA01"]
HORIZON = 168
BASE_DAYS = 7


def fetch_ensemble():
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "srazky-monitor/1.0"}), timeout=90) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            err = e
            time.sleep(2 ** attempt)
    raise SystemExit(f"Open-Meteo nedostupné: {err}")


def ensemble_matrix(doc):
    """-> (hodiny jako int h od epochy, matice členů × hodin, názvy modelů)."""
    hrs = [int(dt.datetime.fromisoformat(t).replace(tzinfo=dt.timezone.utc).timestamp() // 3600) for t in doc["hourly"]["time"]]
    rows, names = [], []
    for k, v in doc["hourly"].items():
        if not k.startswith("precipitation"):
            continue
        a = np.array([np.nan if x is None else x for x in v], dtype=float)
        rows.append(a)
        names.append(k)
    return np.array(hrs), np.vstack(rows), names


def simulate(q0, base, P, a, g, loss):
    q, out = q0, np.empty(len(P))
    for k, p in enumerate(P):
        q = a * q + g * max(0.0, p - loss)
        out[k] = base + q
    return out


def base_series(H, q):
    out = np.full(len(H), np.nan)
    for i in range(len(H)):
        seg = H[max(0, i - 24 * BASE_DAYS):i + 1]
        seg = seg[~np.isnan(seg)]
        if len(seg):
            out[i] = min(np.percentile(seg, q), H[i]) if not np.isnan(H[i]) else np.percentile(seg, q)
    return out


def fit(H, P, Bs):
    n = len(H)
    B = Bs[0]
    starts = [s for s in range(24 * BASE_DAYS, n - 49, 6)
              if not np.isnan(H[s:s + 49]).any() and not np.isnan(P[s:s + 49]).any() and not np.isnan(B[s])]
    wet = [s for s in starts if P[s + 1:s + 37].sum() >= 5]
    hz = np.array([12, 24, 48])
    best = None
    for bq, B in Bs.items():
      for a in (0.9, 0.93, 0.95, 0.96, 0.97, 0.975, 0.98, 0.985, 0.99, 0.995):
        for g in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.2, 1.4, 1.7, 2.0):
            for loss in (0.0, 0.1, 0.2, 0.3, 0.5, 0.8, 1.0):
                # skóre: deštivé situace (12/24/48 h) + všechny situace na 48 h, aby model neujížděl ani za sucha
                e = [simulate(H[s] - B[s], B[s], P[s + 1:s + 49], a, g, loss)[hz - 1] - H[s + hz] for s in wet]
                d = [simulate(H[s] - B[s], B[s], P[s + 1:s + 49], a, g, loss)[47] - H[s + 48] for s in starts[::4]]
                mae = float(np.abs(e).mean()) + float(np.abs(d).mean())
                if best is None or mae < best[0]:
                    best = (mae, bq, a, g, loss)
    _, bq, a, g, loss = best
    B = Bs[bq]
    # historická chyba podle horizontu (všechna období, se skutečnými srážkami)
    long_starts = [s for s in starts[::2] if s + HORIZON < n and not np.isnan(H[s:s + HORIZON + 1]).any()
                   and not np.isnan(P[s:s + HORIZON + 1]).any()]
    err = np.array([simulate(H[s] - B[s], B[s], P[s + 1:s + HORIZON + 1], a, g, loss) - H[s + 1:s + HORIZON + 1] for s in long_starts])
    q10, q90 = np.percentile(err, 10, axis=0), np.percentile(err, 90, axis=0)
    wet_m = np.abs([simulate(H[s] - B[s], B[s], P[s + 1:s + 49], a, g, loss)[hz - 1] - H[s + hz] for s in wet]).mean(axis=0)
    wet_p = np.abs([H[s] - H[s + hz] for s in wet]).mean(axis=0)
    info = {"zaklad_percentil_7d": bq, "a": a, "g_cm_na_mm": g, "ztrata_mm_h": loss, "polocas_opadani_h": round(float(np.log(0.5) / np.log(a)), 1),
            "chyba_dest_cm": {f"{h}h": round(float(m), 2) for h, m in zip(hz, wet_m)},
            "chyba_beze_zmeny_cm": {f"{h}h": round(float(m), 2) for h, m in zip(hz, wet_p)},
            "pocet_destivych_situaci": len(wet), "pocet_test_situaci": len(long_starts)}
    return B, a, g, loss, q10, q90, info


def iso(h: int) -> str:
    return dt.datetime.fromtimestamp(h * 3600, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main() -> None:
    level, rain = analyza.load()
    h0, H, R = analyza.series(level, {k: rain[k] for k in RAIN_STATIONS})
    with np.errstate(all="ignore"):
        P = np.nanmean(np.vstack([R[k] for k in RAIN_STATIONS]), axis=0)
    Bs = {q: base_series(H, q) for q in (0, 10, 25, 50)}
    B, a, g, loss, q10, q90, info = fit(H, P, Bs)

    s = int(np.where(~np.isnan(H))[0][-1])  # poslední hodina s hladinou
    t_s = h0 + s
    hrs, M, names = ensemble_matrix(fetch_ensemble())
    fut = np.arange(t_s + 1, t_s + 1 + HORIZON)
    idx = {h: i for i, h in enumerate(hrs)}
    ens = np.full((M.shape[0], HORIZON), np.nan)
    for k, h in enumerate(fut):
        # už naměřené srážky po poslední hladině mají přednost před předpovědí
        obs = P[h - h0] if h - h0 < len(P) else np.nan
        if not np.isnan(obs):
            ens[:, k] = obs
        elif h in idx:
            ens[:, k] = M[:, idx[h]]
    # členy končí v různý čas (ICON ~7,5 dne); horizont = kam dosahuje aspoň polovina členů
    cover = np.array([np.argmax(np.isnan(r)) if np.isnan(r).any() else HORIZON for r in ens])
    hz = int(np.sort(cover)[len(cover) // 2]) if len(cover) else 0
    if hz < 24:
        raise SystemExit("Předpověď je příliš krátká")
    ens = ens[cover >= hz][:, :hz]
    fut = fut[:hz]

    sims = np.array([simulate(H[s] - B[s], B[s], m, a, g, loss) for m in ens])
    lev_med = np.median(sims, axis=0)
    lev_lo = np.percentile(sims, 10, axis=0) + q10[:hz]
    lev_hi = np.percentile(sims, 90, axis=0) + q90[:hz]

    now_h = int(dt.datetime.now(dt.timezone.utc).timestamp() // 3600)
    from_now = fut > now_h
    def sums(hours):
        sel = from_now & (fut <= now_h + hours)
        tot = ens[:, sel].sum(axis=1)
        return {"median": round(float(np.median(tot)), 1), "p10": round(float(np.percentile(tot, 10)), 1),
                "p90": round(float(np.percentile(tot, 90)), 1), "pravdepodobnost_nad_5mm": round(float((tot >= 5).mean()), 2)}

    def at(hours):
        k = min(hz - 1, max(0, now_h + hours - t_s - 1))
        return {"cas": iso(int(fut[k])), "median": round(float(lev_med[k]), 1), "p10": round(float(lev_lo[k]), 1), "p90": round(float(lev_hi[k]), 1)}

    out = {
        "vygenerovano": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "zdroj": "Open-Meteo Ensemble API (ECMWF IFS, DWD ICON, NOAA GFS)",
        "poloha": {"lat": LAT, "lon": LON},
        "pocet_clenu": int(len(ens)),
        "horizont_do": iso(int(fut[-1])),
        "model": info,
        "start": {"cas": iso(t_s), "hladina_cm": round(float(H[s]), 1), "zakladni_hladina_cm": round(float(B[s]), 1)},
        "srazky": {"24h": sums(24), "48h": sums(48), "3d": sums(72), "7d": sums(168)},
        "hladina": {"24h": at(24), "48h": at(48), "3d": at(72), "7d": at(168)},
        "hodinove": {
            "cas": [iso(int(h)) for h in fut],
            "srazky_median": [round(float(x), 2) for x in np.median(ens, axis=0)],
            "srazky_p90": [round(float(x), 2) for x in np.percentile(ens, 90, axis=0)],
            "hladina_median": [round(float(x), 1) for x in lev_med],
            "hladina_p10": [round(float(x), 1) for x in lev_lo],
            "hladina_p90": [round(float(x), 1) for x in lev_hi],
        },
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Model: a={a} g={g} ztráta={loss}; chyba 48h v dešti {info['chyba_dest_cm']['48h']} cm "
          f"(beze změny {info['chyba_beze_zmeny_cm']['48h']} cm)")
    print("Srážky:", {k: v["median"] for k, v in out["srazky"].items()}, "| hladina:", {k: v["median"] for k, v in out["hladina"].items()})


if __name__ == "__main__":
    main()
