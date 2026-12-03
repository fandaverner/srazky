#!/usr/bin/env python3
"""Export do Excelu (tabulky + grafy) a hotové prezentace PowerPoint.

Výstup: docs/export/hladina_srazky.xlsx a docs/export/prezentace.pptx
"""
from __future__ import annotations

import csv
import datetime as dt
import json
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.util import Emu, Inches, Pt

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
OUT = ROOT / "docs" / "export"
TZ = ZoneInfo("Europe/Prague")

STATIONS = [
    ("P1HVOZ01", "Hvozdec-Mrtník", True, "F47230"),
    ("L2STRA01", "Strašice", True, "00B894"),
    ("IZAJEO6", "Zaječov (WU, neoficiální)", False, "6A4CE2"),
    ("ISTRAI39", "Strašice (WU, neoficiální)", False, "EE7FAC"),
]
LEVEL_COLOR = "257DE0"
HEAD_FILL = PatternFill("solid", fgColor="E8EEF7")
BOLD = Font(bold=True)


def read(name: str) -> list[dict]:
    p = DATA / name
    if not p.exists():
        return []
    with p.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def local(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(TZ).replace(tzinfo=None)


def f(s: str):
    return None if s in ("", None) else float(s)


def load():
    level = [(local(r["cas_utc"]), f(r["hladina_cm"]), f(r["prutok_m3s"]), f(r["teplota_c"])) for r in read("horovice.csv")]
    rain: dict[str, dict[dt.datetime, float]] = defaultdict(dict)
    for name in ("srazky.csv", "srazky_wu.csv"):
        for r in read(name):
            if r["srazka_mm"] != "":
                rain[r["stanice"]][local(r["cas_utc"])] = float(r["srazka_mm"])
    stations = [s for s in STATIONS if rain.get(s[0])]
    an = json.loads((DATA / "analyza.json").read_text(encoding="utf-8")) if (DATA / "analyza.json").exists() else None
    return level, rain, stations, an


def daily(level, rain, stations):
    days: dict[dt.date, dict] = defaultdict(lambda: {"h": [], "q": [], "w": []})
    for t, h, q, w in level:
        d = days[t.date()]
        if h is not None: d["h"].append(h)
        if q is not None: d["q"].append(q)
        if w is not None: d["w"].append(w)
    r = {s[0]: defaultdict(float) for s in stations}
    for sid, *_ in stations:
        for t, v in rain[sid].items():
            r[sid][(t - dt.timedelta(seconds=1)).date()] += v  # hodina končící o půlnoci patří předchozímu dni
    all_days = sorted(set(days) | {d for x in r.values() for d in x})
    rows = []
    for d in all_days:
        x = days.get(d, {"h": [], "q": [], "w": []})
        avg = lambda a: round(sum(a) / len(a), 3) if a else None
        rows.append([d, min(x["h"]) if x["h"] else None, avg(x["h"]), max(x["h"]) if x["h"] else None,
                     avg(x["q"]), avg(x["w"])] +
                    [round(r[s[0]][d], 1) if d in r[s[0]] else None for s in stations])
    return rows


def hourly(level, rain, stations, days=90):
    start = dt.datetime.now(TZ).replace(tzinfo=None) - dt.timedelta(days=days)
    lv: dict[dt.datetime, list] = defaultdict(list)
    for t, h, q, _ in level:
        if t >= start and h is not None:
            lv[t.replace(minute=0) + dt.timedelta(hours=1) if t.minute else t].append((h, q))
    hours = sorted(set(lv) | {t for s in stations for t in rain[s[0]] if t >= start})
    rows = []
    for t in hours:
        v = lv.get(t, [])
        rows.append([t, round(sum(a for a, _ in v) / len(v), 1) if v else None,
                     round(sum(b for _, b in v if b is not None) / len(v), 4) if v else None] +
                    [rain[s[0]].get(t) for s in stations])
    return rows


def sheet_table(ws, header, rows, widths=None, numfmt=None):
    ws.append(header)
    for c in ws[1]:
        c.font = BOLD
        c.fill = HEAD_FILL
        c.alignment = Alignment(wrap_text=True, vertical="center")
    for r in rows:
        ws.append(r)
    ws.freeze_panes = "A2"
    for i, w in enumerate(widths or [], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    if numfmt:
        for col, fmt in numfmt.items():
            for c in ws[col][1:]:
                c.number_format = fmt


def write_xlsx(level, rain, stations, an, drows, hrows):
    wb = Workbook()
    ws = wb.active
    ws.title = "Přehled"
    now = dt.datetime.now(TZ)
    last = next((x for x in reversed(level) if x[1] is not None), None)
    ws["A1"] = "Hladina Hořovice (Červený potok) a srážky"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Vygenerováno {now:%d.%m.%Y %H:%M}. Zdroj: ČHMÚ open data; stanice WU jsou neoficiální a mohou obsahovat chyby měření."
    if last:
        ws["A4"], ws["B4"] = "Poslední hladina [cm]", last[1]
        ws["A5"], ws["B5"] = "Průtok [m³/s]", last[2]
        ws["A6"], ws["B6"] = "Čas měření", last[0]
        ws["B6"].number_format = "d.m.yyyy h:mm"
    row = 8
    if an and an["stanice"]:
        ws.cell(row, 1, "Vliv stanic na hladinu (pořadí)").font = BOLD
        row += 1
        hdr = ["Pořadí", "Stanice", "Oficiální", "Korelace (0–1)", "Zpoždění odezvy [h]", "Vzestup [cm na 1 mm]", "Hodin dat"]
        for i, h in enumerate(hdr, 1):
            c = ws.cell(row, i, h); c.font = BOLD; c.fill = HEAD_FILL
        for k, s in enumerate(an["stanice"], 1):
            v = s["spolecne_obdobi"] or s["cele_obdobi"]
            row += 1
            for i, val in enumerate([k, s["nazev"], "ano" if s["oficialni"] else "NE", v["korelace_max"], v["zpozdeni_h"], v["cm_na_mm"], v["n_hodin"]], 1):
                ws.cell(row, i, val)
        row += 2
        ws.cell(row, 1, an["metoda"])
    ws.column_dimensions["A"].width = 26
    for col in "BCDEFG":
        ws.column_dimensions[col].width = 18

    # Denní data + grafy
    wd = wb.create_sheet("Denní data")
    hdr = ["Datum", "Hladina min [cm]", "Hladina průměr [cm]", "Hladina max [cm]", "Průtok průměr [m³/s]", "Teplota vody [°C]"] + \
          [f"Srážky {s[1]} [mm]" for s in stations]
    sheet_table(wd, hdr, drows, [12, 11, 11, 11, 12, 11] + [14] * len(stations), {"A": "d.m.yyyy"})
    n = len(drows) + 1
    lc = LineChart()
    lc.title = "Denní maximum hladiny – Hořovice"
    lc.y_axis.title = "cm"
    lc.height, lc.width = 8, 26
    lc.add_data(Reference(wd, min_col=4, min_row=1, max_row=n), titles_from_data=True)
    lc.set_categories(Reference(wd, min_col=1, min_row=2, max_row=n))
    lc.series[0].graphicalProperties.line.solidFill = LEVEL_COLOR
    lc.series[0].smooth = False
    lc.x_axis.number_format = "d.m."
    lc.legend = None
    wd.add_chart(lc, f"{get_column_letter(len(hdr) + 2)}2")
    bc = BarChart()
    bc.title = "Denní srážky"
    bc.y_axis.title = "mm"
    bc.height, bc.width = 8, 26
    bc.add_data(Reference(wd, min_col=7, max_col=6 + len(stations), min_row=1, max_row=n), titles_from_data=True)
    bc.set_categories(Reference(wd, min_col=1, min_row=2, max_row=n))
    for ser, s in zip(bc.series, stations):
        ser.graphicalProperties.solidFill = s[3]
        ser.graphicalProperties.line.solidFill = s[3]
    bc.x_axis.number_format = "d.m."
    wd.add_chart(bc, f"{get_column_letter(len(hdr) + 2)}20")

    wh = wb.create_sheet("Hodinová data (90 dní)")
    sheet_table(wh, ["Čas (místní, konec hodiny)", "Hladina [cm]", "Průtok [m³/s]"] + [f"{s[1]} [mm/h]" for s in stations],
                hrows, [20, 11, 12] + [14] * len(stations), {"A": "d.m.yyyy h:mm"})

    if an and an["epizody"]:
        we = wb.create_sheet("Srážkové epizody")
        ids = list(an["epizody"][0]["srazky_24h_mm"])
        names = {s[0]: s[1] for s in STATIONS}
        sheet_table(we, ["Konec srážek"] + [f"{names.get(i, i)} 24h [mm]" for i in ids] +
                    ["Hladina před [cm]", "Max. hladina [cm]", "Vzestup [cm]", "Do vrcholu [h]"],
                    [[local(e["konec_srazek"])] + [e["srazky_24h_mm"].get(i) for i in ids] +
                     [e["hladina_pred_cm"], e["hladina_max_cm"], e["vzestup_cm"], e["doba_do_vrcholu_h"]] for e in reversed(an["epizody"])],
                    [18] + [14] * len(ids) + [12, 12, 11, 11], {"A": "d.m.yyyy h:mm"})

    wr = wb.create_sheet("Hladina 10min")
    sheet_table(wr, ["Čas (místní)", "Hladina [cm]", "Průtok [m³/s]", "Teplota vody [°C]"],
                [list(x) for x in level], [18, 11, 12, 12], {"A": "d.m.yyyy h:mm"})
    OUT.mkdir(parents=True, exist_ok=True)
    wb.save(OUT / "hladina_srazky.xlsx")


# ---------- PowerPoint ----------
INK = RGBColor(0x19, 0x19, 0x19)
INK2 = RGBColor(0x66, 0x66, 0x66)


def text(slide, x, y, w, h, s, size=18, bold=False, color=INK):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    for i, line in enumerate(s.split("\n")):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = line
        p.font.size = Pt(size)
        p.font.bold = bold
        p.font.color.rgb = color
    return tb


def title(prs, t, sub=None):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    text(s, 0.6, 0.35, 12, 0.8, t, 28, True)
    if sub:
        text(s, 0.6, 1.0, 12, 0.5, sub, 14, color=INK2)
    return s


def table(slide, x, y, w, rows, col_w=None, size=12):
    shp = slide.shapes.add_table(len(rows), len(rows[0]), Inches(x), Inches(y), Inches(w), Inches(0.35 * len(rows)))
    t = shp.table
    for i, r in enumerate(rows):
        for j, v in enumerate(r):
            c = t.cell(i, j)
            c.text = "–" if v is None else str(v)
            for p in c.text_frame.paragraphs:
                p.font.size = Pt(size)
                p.font.bold = i == 0
    if col_w:
        for j, cw in enumerate(col_w):
            t.columns[j].width = Inches(cw)
    return t


def write_pptx(level, rain, stations, an, drows):
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    now = dt.datetime.now(TZ)

    s = prs.slides.add_slide(prs.slide_layouts[6])
    text(s, 0.8, 2.4, 11.5, 1.2, "Hladina Červeného potoka v Hořovicích a srážky", 40, True)
    text(s, 0.8, 3.7, 11.5, 0.8, f"Automatický přehled z dat ČHMÚ · stav k {now:%d.%m.%Y %H:%M}", 20, color=INK2)

    last = next((x for x in reversed(level) if x[1] is not None), None)
    s = title(prs, "Aktuální stav", f"Poslední měření {last[0]:%d.%m.%Y %H:%M}" if last else None)
    cards = []
    if last:
        day_ago = next((x for x in reversed(level) if x[1] is not None and x[0] <= last[0] - dt.timedelta(hours=24)), None)
        diff = f"{last[1] - day_ago[1]:+.0f} cm za 24 h" if day_ago else ""
        cards += [("Hladina", f"{last[1]:.0f} cm", diff), ("Průtok", f"{last[2]:.3f} m³/s".replace(".", ","), f"teplota vody {last[3]} °C")]
    cutoff = now.replace(tzinfo=None) - dt.timedelta(hours=24)
    for sid, name, ofi, _ in stations:
        tot = sum(v for t, v in rain[sid].items() if t > cutoff)
        cards.append((name, f"{tot:.1f} mm".replace(".", ","), "srážky za 24 h"))
    for i, (k, v, n) in enumerate(cards):
        x = 0.6 + (i % 3) * 4.1
        y = 1.8 + (i // 3) * 2.4
        text(s, x, y, 3.9, 0.5, k, 16, color=INK2)
        text(s, x, y + 0.45, 3.9, 0.9, v, 36, True)
        text(s, x, y + 1.35, 3.9, 0.5, n, 14, color=INK2)

    png = ROOT / "docs" / "graf.png"
    if png.exists():
        s = title(prs, "Hladina a srážky za posledních 30 dní")
        s.shapes.add_picture(str(png), Inches(1.4), Inches(1.15), height=Inches(6.1))

    recent = drows[-30:]
    if recent and stations:
        s = title(prs, "Denní srážky podle stanic – 30 dní", "Neoficiální stanice WU mohou obsahovat chyby měření.")
        cd = CategoryChartData()
        cd.categories = [r[0].strftime("%d.%m.") for r in recent]
        for k, st in enumerate(stations):
            cd.add_series(st[1], [r[6 + k] or 0 for r in recent])
        ch = s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.6), Inches(1.5), Inches(12.1), Inches(5.6), cd).chart
        ch.has_legend = True
        ch.legend.position = XL_LEGEND_POSITION.TOP
        ch.legend.include_in_layout = False
        ch.value_axis.has_major_gridlines = True
        ch.category_axis.tick_labels.font.size = Pt(10)
        for ser, st in zip(ch.series, stations):
            ser.format.fill.solid()
            ser.format.fill.fore_color.rgb = RGBColor.from_string(st[3])

        s = title(prs, "Hladina – denní maximum za celé období")
        cd = CategoryChartData()
        allrows = [r for r in drows if r[3] is not None]
        cd.categories = [r[0] for r in allrows]  # data → osa s datem a automatickým rozestupem popisků
        cd.add_series("Max. hladina [cm]", [r[3] for r in allrows])
        ch = s.shapes.add_chart(XL_CHART_TYPE.LINE, Inches(0.6), Inches(1.2), Inches(12.1), Inches(5.9), cd).chart
        ch.has_legend = False
        ch.series[0].format.line.color.rgb = RGBColor.from_string(LEVEL_COLOR)
        ch.series[0].format.line.width = Pt(2)
        ch.series[0].smooth = False
        ch.category_axis.tick_labels.font.size = Pt(10)
        ch.category_axis.tick_labels.number_format = "d.m.yy"
        ch.category_axis.tick_labels.number_format_is_linked = False

    if an and an["stanice"]:
        best = an["stanice"][0]
        bv = best["spolecne_obdobi"] or best["cele_obdobi"]
        s = title(prs, "Která stanice má největší vliv na hladinu",
                  f"Nejlépe odpovídá {best['nazev']}: korelace {bv['korelace_max']:.2f}, odezva potoka zhruba {bv['zpozdeni_h']} h.")
        rows = [["Pořadí", "Stanice", "Oficiální", "Korelace", "Zpoždění [h]", "cm na 1 mm", "Hodin dat"]]
        for k, st in enumerate(an["stanice"], 1):
            v = st["spolecne_obdobi"] or st["cele_obdobi"]
            rows.append([k, st["nazev"], "ano" if st["oficialni"] else "NE (možné chyby)", f"{v['korelace_max']:.2f}",
                         v["zpozdeni_h"], f"{v['cm_na_mm']:.2f}", v["n_hodin"]])
        table(s, 0.6, 1.7, 12.1, rows, [1.0, 3.2, 2.2, 1.4, 1.5, 1.4, 1.4], 14)
        text(s, 0.6, 2.0 + 0.4 * len(rows), 12.1, 1.5,
             an["metoda"] + "\nKorelace 1 = dokonalá shoda. Stanice blízko sebe jsou si podobné, rozdíly mezi nimi jsou proto malé.", 13, color=INK2)

    if an and an["epizody"]:
        ev = sorted(an["epizody"], key=lambda e: e["vzestup_cm"], reverse=True)[:8]
        names = {s_[0]: s_[1].split(" (")[0] + (" (WU)" if not s_[2] else "") for s_ in STATIONS}
        ids = list(ev[0]["srazky_24h_mm"])
        s = title(prs, "Největší srážkové epizody", "Úhrn za 24 h a nejvyšší vzestup hladiny do 48 h.")
        rows = [["Konec srážek"] + [names.get(i, i) + " [mm]" for i in ids] + ["Vzestup [cm]", "Max. hladina [cm]"]]
        for e in ev:
            rows.append([local(e["konec_srazek"]).strftime("%d.%m.%Y %H:%M")] + [e["srazky_24h_mm"].get(i) for i in ids] +
                        [e["vzestup_cm"], e["hladina_max_cm"]])
        table(s, 0.6, 1.6, 12.1, rows, size=13)

    fcp = DATA / "predpoved.json"
    if fcp.exists():
        fc = json.loads(fcp.read_text(encoding="utf-8"))
        s = title(prs, "Předpověď srážek a odhad hladiny",
                  f"Ensemble {fc['pocet_clenu']} běhů (ECMWF, ICON, GFS), vytvořeno {local(fc['vygenerovano']):%d.%m.%Y %H:%M}. Hladina je jen odhad modelu.")
        lab = {"24h": "24 hodin", "48h": "48 hodin", "3d": "3 dny", "7d": "týden"}
        rows = [["Období", "Srážky – medián [mm]", "Srážky – rozpětí [mm]", "Šance ≥ 5 mm", "Hladina – odhad [cm]", "Hladina – rozpětí [cm]"]]
        for k, name in lab.items():
            r, lv = fc["srazky"][k], fc["hladina"][k]
            rows.append([name, f"{r['median']:.1f}", f"{r['p10']:.1f}–{r['p90']:.1f}", f"{r['pravdepodobnost_nad_5mm'] * 100:.0f} %",
                         f"{lv['median']:.0f}", f"{lv['p10']:.0f}–{lv['p90']:.0f}"])
        table(s, 0.6, 1.7, 12.1, rows, size=15)
        m = fc["model"]
        text(s, 0.6, 4.2, 12.1, 2.5,
             f"Výchozí hladina {fc['start']['hladina_cm']:.0f} cm. Model z minulých dat: 1 mm srážek ≈ {m['g_cm_na_mm']} cm vzestupu, "
             f"poločas opadání {m['polocas_opadani_h']} h. Průměrná chyba na 48 h při dešti {m['chyba_dest_cm']['48h']} cm "
             f"(odhad „beze změny“ {m['chyba_beze_zmeny_cm']['48h']} cm). Nepočítá s táním sněhu ani zamrzáním.", 14, color=INK2)

    s = title(prs, "Data a metodika")
    text(s, 0.6, 1.4, 12.1, 5.5,
         "• Hladina, průtok a teplota vody: ČHMÚ, stanice Hořovice – Červený potok (10min data).\n"
         "• Srážky: ČHMÚ Hvozdec-Mrtník (P1HVOZ01) a Strašice (L2STRA01), hodinové úhrny.\n"
         "• Neoficiální stanice Weather Underground (IZAJEO6 Zaječov, ISTRAI39 Strašice) jsou amatérské; "
         "data mohou obsahovat chyby měření.\n"
         "• Data se stahují automaticky každých 6 hodin, jde o provozní neověřená data.\n"
         "• Stupně povodňové aktivity Hořovice: 1. SPA 90 cm, 2. SPA 110 cm, 3. SPA 140 cm.\n"
         f"• Vygenerováno {now:%d.%m.%Y %H:%M}.", 18)
    prs.save(OUT / "prezentace.pptx")


def main() -> None:
    level, rain, stations, an = load()
    drows = daily(level, rain, stations)
    hrows = hourly(level, rain, stations)
    write_xlsx(level, rain, stations, an, drows, hrows)
    write_pptx(level, rain, stations, an, drows)
    print(f"Export hotov: {len(drows)} dní, {len(hrows)} hodin, {len(stations)} stanic")


if __name__ == "__main__":
    main()
