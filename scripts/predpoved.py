#!/usr/bin/env python3
"""Předpověď srážek (ensemble Open-Meteo) a odhad vývoje hladiny v Hořovicích.

Model hladiny (nafitovaný při každém běhu na minulých datech):
    H(t) = B + Q(t)
    Q(t+1) = a * Q(t) + g * max(0, P(t+1) - ztráta)
- B   = základní hladina = percentil hladiny za posledních 7 dní (volí se při fitu)
- Q   = „rychlá“ složka nad základem, po dešti exponenciálně opadá (a)
- P   = hodinový úhrn srážek v povodí (průměr Hvozdec + Strašice)
- g   = o kolik cm hladina stoupne na 1 mm účinné srážky, ztráta = mm/h, které se vsáknou
Parametry se při každém běhu znovu učí z celé naměřené historie (mřížkové hledání,
aby co nejlépe seděly předpovědi na 12/24/48 h se skutečně naměřenými srážkami);
posledních 45 dní má trojnásobnou váhu, takže se model průběžně přizpůsobuje.

Sníh: když je k dispozici teplota (scripts/fetch_teplota.py), srážky pod 0,5 °C
se ukládají jako sníh a při oblevě tají (ddf mm/h na 1 °C). Míru tání se model
také učí; hodnota 0 znamená, že sníh nepomáhá.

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


T_SNOW = 0.5   # °C: pod touto teplotou padá sníh (ukládá se, neodtéká)
RECENT_DAYS = 45  # nedávné situace mají při učení vyšší váhu
RECENT_W = 3.0


def snow_inputs(P, T, ddf):
    """Účinný přísun vody (déšť + tání) a zásoba sněhu pro celé období.
    ddf = mm tání za hodinu na 1 °C nad nulou (0 = model bez sněhu)."""
    n = len(P)
    inp, S = np.empty(n), np.zeros(n)
    snow = 0.0
    for i in range(n):
        p, t = P[i], T[i]
        if np.isnan(p):
            p = 0.0
        if ddf > 0 and not np.isnan(t):
            if t <= T_SNOW:
                snow += p
                p = 0.0
            melt = min(snow, ddf * max(0.0, t))
            snow -= melt
            p += melt
        inp[i], S[i] = p, snow
    return inp, S


def simulate(q0, base, P, a, g, loss, T=None, snow0=0.0, ddf=0.0):
    q, snow, out = q0, snow0, np.empty(len(P))
    for k, p in enumerate(P):
        if ddf > 0 and T is not None and not np.isnan(T[k]):
            if T[k] <= T_SNOW:
                snow += p
                p = 0.0
            melt = min(snow, ddf * max(0.0, T[k]))
            snow -= melt
            p += melt
        q = a * q + g * max(0.0, p - loss)
        out[k] = base + q
    return out


def sim_vec(S, H, B, I, a, g, loss, L=48):
    """Vektorová simulace z mnoha startů najednou (I = účinný přísun vody)."""
    q = H[S] - B[S]
    out = np.empty((len(S), L))
    for j in range(L):
        q = a * q + g * np.maximum(0.0, I[S + 1 + j] - loss)
        out[:, j] = B[S] + q
    return out


def base_series(H, q):
    out = np.full(len(H), np.nan)
    for i in range(len(H)):
        seg = H[max(0, i - 24 * BASE_DAYS):i + 1]
        seg = seg[~np.isnan(seg)]
        if len(seg):
            out[i] = min(np.percentile(seg, q), H[i]) if not np.isnan(H[i]) else np.percentile(seg, q)
    return out


def fit(H, P, T, Bs):
    n = len(H)
    have_T = (~np.isnan(T)).mean() > 0.5
    ddfs = (0.0, 0.1, 0.2, 0.35, 0.5) if have_T else (0.0,)
    inputs = {d: snow_inputs(P, T, d) for d in ddfs}
    B0 = Bs[0]
    starts = np.array([s for s in range(24 * BASE_DAYS, n - HORIZON - 1, 6)
                       if not np.isnan(H[s:s + 49]).any() and not np.isnan(P[s:s + 49]).any() and not np.isnan(B0[s])])
    wet = np.array([s for s in starts if inputs[ddfs[-1]][0][s + 1:s + 37].sum() >= 5 or P[s + 1:s + 37].sum() >= 5])
    recent = n - 24 * RECENT_DAYS
    w_wet = np.where(wet >= recent, RECENT_W, 1.0)[:, None]
    dry = starts[::4]
    w_dry = np.where(dry >= recent, RECENT_W, 1.0)
    hz = np.array([12, 24, 48])
    best = None
    for ddf in ddfs:
        I = inputs[ddf][0]
        for bq, B in Bs.items():
            for a in (0.9, 0.93, 0.95, 0.96, 0.97, 0.975, 0.98, 0.985, 0.99, 0.995):
                for g in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.2, 1.4, 1.7, 2.0):
                    for loss in (0.0, 0.1, 0.2, 0.3, 0.5, 0.8, 1.0):
                        e = sim_vec(wet, H, B, I, a, g, loss)[:, hz - 1] - H[wet[:, None] + hz]
                        d = sim_vec(dry, H, B, I, a, g, loss)[:, 47] - H[dry + 48]
                        sc = float((np.abs(e) * w_wet).sum() / (w_wet.sum() * 3)) + float((np.abs(d) * w_dry).sum() / w_dry.sum())
                        if best is None or sc < best[0]:
                            best = (sc, ddf, bq, a, g, loss)
    _, ddf, bq, a, g, loss = best
    B = Bs[bq]
    I, snow = inputs[ddf]
    # historická chyba podle horizontu (se skutečnými srážkami)
    long_starts = np.array([s for s in starts[::2] if not np.isnan(H[s:s + HORIZON + 1]).any()])
    err = sim_vec(long_starts, H, B, I, a, g, loss, HORIZON) - H[long_starts[:, None] + np.arange(1, HORIZON + 1)]
    q10, q90 = np.percentile(err, 10, axis=0), np.percentile(err, 90, axis=0)
    wet_m = np.abs(sim_vec(wet, H, B, I, a, g, loss)[:, hz - 1] - H[wet[:, None] + hz]).mean(axis=0)
    wet_p = np.abs(H[wet][:, None] - H[wet[:, None] + hz]).mean(axis=0)
    rec = wet[wet >= recent]
    rec_m = np.abs(sim_vec(rec, H, B, I, a, g, loss)[:, 47] - H[rec + 48]).mean() if len(rec) else None
    info = {"zaklad_percentil_7d": bq, "a": a, "g_cm_na_mm": g, "ztrata_mm_h": loss, "polocas_opadani_h": round(float(np.log(0.5) / np.log(a)), 1),
            "tani_mm_h_na_stupen": ddf, "teplota_k_dispozici": bool(have_T),
            "chyba_dest_cm": {f"{h}h": round(float(m), 2) for h, m in zip(hz, wet_m)},
            "chyba_beze_zmeny_cm": {f"{h}h": round(float(m), 2) for h, m in zip(hz, wet_p)},
            "chyba_dest_poslednich_45_dni_48h_cm": None if rec_m is None else round(float(rec_m), 2),
            "pocet_destivych_situaci": int(len(wet)), "pocet_test_situaci": int(len(long_starts)),
            "naucen_z_dat_do": None}
    return B, a, g, loss, ddf, snow, q10, q90, info


def load_temperature(h0: int, n: int):
    """-> (T pro minulost zarovnané na řadu, dict hodina→T pro budoucnost)."""
    import csv
    T = np.full(n, np.nan)
    fut = {}
    d = ROOT / "docs" / "data"
    for name, target in (("teplota.csv", None), ("teplota_predpoved.csv", fut)):
        p = d / name
        if not p.exists():
            continue
        with p.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                h = int(dt.datetime.fromisoformat(r["cas_utc"].replace("Z", "+00:00")).timestamp() // 3600)
                v = float(r["teplota_c"])
                if target is None:
                    if 0 <= h - h0 < n:
                        T[h - h0] = v
                else:
                    target[h] = v
    return T, fut


def iso(h: int) -> str:
    return dt.datetime.fromtimestamp(h * 3600, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main() -> None:
    level, rain = analyza.load()
    h0, H, R = analyza.series(level, {k: rain[k] for k in RAIN_STATIONS})
    with np.errstate(all="ignore"):
        P = np.nanmean(np.vstack([R[k] for k in RAIN_STATIONS]), axis=0)
    Bs = {q: base_series(H, q) for q in (0, 10, 25, 50)}
    T, T_fut = load_temperature(h0, len(H))
    B, a, g, loss, ddf, snow, q10, q90, info = fit(H, P, T, Bs)
    info["naucen_z_dat_do"] = iso(h0 + int(np.where(~np.isnan(H))[0][-1]))
    # zpětný odhad: co by dnešní model řekl 24 h předem (se skutečně naměřenými srážkami)
    I_all, _ = snow_inputs(P, T, ddf)
    last = int(np.where(~np.isnan(H))[0][-1])
    hs = np.array([i for i in range(max(24 * BASE_DAYS, last - 24 * 120), last - 23)
                   if not np.isnan(H[i]) and not np.isnan(B[i]) and np.isnan(P[i + 1:i + 25]).sum() <= 2])  # drobné výpadky = 0 mm
    hind = sim_vec(hs, H, B, I_all, a, g, loss, 24)[:, 23] if len(hs) else np.array([])
    zpetny = {"cas": [iso(h0 + int(i) + 24) for i in hs], "hladina_24h": [round(float(v), 1) for v in hind]}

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

    Tf = np.array([T[h - h0] if h - h0 < len(T) and not np.isnan(T[h - h0]) else T_fut.get(int(h), np.nan) for h in fut])
    sims = np.array([simulate(H[s] - B[s], B[s], m, a, g, loss, Tf, float(snow[s]), ddf) for m in ens])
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
        "snih_zasoba_mm": round(float(snow[s]), 1),
        "zpetny_odhad": zpetny,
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
    print(f"Model: tání={ddf} sníh={snow[s]:.1f} mm, a={a} g={g} ztráta={loss}; chyba 48h v dešti {info['chyba_dest_cm']['48h']} cm "
          f"(beze změny {info['chyba_beze_zmeny_cm']['48h']} cm)")
    print("Srážky:", {k: v["median"] for k, v in out["srazky"].items()}, "| hladina:", {k: v["median"] for k, v in out["hladina"].items()})


if __name__ == "__main__":
    main()
