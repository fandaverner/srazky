#!/usr/bin/env python3
"""Vykreslí PNG graf (posledních N dní) do docs/graf.png – zobrazuje se v README."""
from __future__ import annotations

import csv
import datetime as dt
import sys
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
OUT = ROOT / "docs" / "graf.png"
TZ = ZoneInfo("Europe/Prague")
DAYS = int(sys.argv[1]) if len(sys.argv) > 1 else 30

SPA = [(90, "1. SPA"), (110, "2. SPA"), (140, "3. SPA")]
# panel = oficiální stanice ČHMÚ + blízká neoficiální stanice WU (šrafovaně)
PANELS = [
    [("P1HVOZ01", "Hvozdec-Mrtník", "#f47230", True), ("IZAJEO6", "Zaječov (WU, neoficiální)", "#6a4ce2", False)],
    [("L2STRA01", "Strašice", "#00b894", True), ("ISTRAI39", "Strašice (WU, neoficiální)", "#ee7fac", False)],
]
STATIONS = [s for p in PANELS for s in p]
PANELS = [[s] for s in STATIONS]  # každá stanice ve vlastním grafu
TEXT, TEXT2, GRID, LEVEL = "#191919", "#666666", "#ececea", "#257de0"


def ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(TZ)


def read(name: str) -> list[dict]:
    p = DATA / name
    if not p.exists():
        return []
    with p.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def main() -> None:
    now = dt.datetime.now(TZ)
    start = now - dt.timedelta(days=DAYS)
    level = [(ts(r["cas_utc"]), float(r["hladina_cm"])) for r in read("horovice.csv") if r["hladina_cm"]]
    level = [x for x in level if x[0] >= start]
    rain: dict[str, dict[dt.date, float]] = {s[0]: defaultdict(float) for s in STATIONS}
    for r in read("srazky.csv") + read("srazky_wu.csv"):
        if r["stanice"] in rain and r["srazka_mm"]:
            t = ts(r["cas_utc"]) - dt.timedelta(seconds=1)  # hodina končící o půlnoci patří předchozímu dni
            if t >= start:
                rain[r["stanice"]][t.date()] += float(r["srazka_mm"])

    plt.rcParams.update({"font.size": 10, "text.color": TEXT, "axes.labelcolor": TEXT2,
                         "xtick.color": TEXT2, "ytick.color": TEXT2, "axes.edgecolor": GRID})
    panels = [p for p in PANELS if rain[p[0][0]]]
    fig, axes = plt.subplots(1 + len(panels), 1, figsize=(11, 4 + 1.9 * len(panels)), sharex=True,
                             gridspec_kw={"height_ratios": [2.4] + [1] * len(panels), "hspace": 0.45})
    ax = axes[0]
    if level:
        x, y = zip(*level)
        ax.plot(x, y, color=LEVEL, lw=2)
        top = max(y)
        for v, label in SPA:
            if v <= top * 1.4:
                ax.axhline(v, color="#8a8a8a", lw=1, ls="--")
                ax.text(1, v, f"{label} ({v} cm) ", transform=ax.get_yaxis_transform(),
                        ha="right", va="bottom", fontsize=9, color=TEXT2)
        last_t, last_v = level[-1]
        ax.set_title(f"Hladina Hořovice (Červený potok) – aktuálně {last_v:.0f} cm ("
                     f"{last_t:%d.%m. %H:%M})", loc="left", fontsize=12)
    ax.set_ylabel("hladina [cm]")

    ymax = max([1.0] + [v for s in rain.values() for v in s.values()]) * 1.15
    for ax, panel in zip(axes[1:], panels):
        present = [st for st in panel if rain[st[0]]]
        w = 0.8 / max(1, len(present))
        parts = []
        for k, (sid, name, color, ofi) in enumerate(present):
            days = sorted(rain[sid])
            vals = [rain[sid][d] for d in days]
            off = dt.timedelta(hours=12) + dt.timedelta(days=w * (k - (len(present) - 1) / 2))
            ax.bar([dt.datetime.combine(d, dt.time(0), TZ) + off for d in days], vals, width=w, color=color if ofi else "white",
                   edgecolor=color, hatch=None if ofi else "////", linewidth=0 if ofi else 1, label=name)
            parts.append(f"{name} {sum(vals):.1f} mm")
        ax.set_ylim(0, ymax)
        ax.set_ylabel("mm/den")
        ax.set_title("Srážky " + ", ".join(parts) + " (denní úhrn)", loc="left", fontsize=11)
        if len(present) > 1:
            ax.legend(loc="upper left", fontsize=8, frameon=False)

    for ax in axes:
        ax.grid(axis="y", color=GRID, lw=1)
        ax.set_axisbelow(True)
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
    axes[-1].set_xlim(start, now)
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%d.%m.", tz=TZ))
    fig.text(0.01, 0.005, f"Zdroj: ČHMÚ open data (neověřená provozní data). Vygenerováno {now:%d.%m.%Y %H:%M}.",
             fontsize=8, color=TEXT2)
    fig.savefig(OUT, dpi=110, bbox_inches="tight", facecolor="white")
    print(f"Uloženo {OUT}")


if __name__ == "__main__":
    main()
