# Hladina Hořovice a srážky

Automatický sběr dat z [ČHMÚ open data](https://opendata.chmi.cz/) a grafy:

- **Hladina, průtok a teplota vody** – vodoměrná stanice Hořovice, Červený potok
  (na webu ČHMÚ [307176](https://www.chmi.cz/namerena-data/merici-stanice/povrchove-vody/307176-horovice), v open datech `0-203-1-196400`), krok 10 min.
- **Hodinové srážky** – Hvozdec, Mrtník (`P1HVOZ01`) a Strašice (`L2STRA01`).

GitHub Actions stahuje data 2× denně (6:17 a 18:17 SEČ), připojuje je do CSV
v `docs/data/` (bez duplicit) a překresluje graf níže. Interaktivní grafy jsou na
GitHub Pages (`docs/index.html`).

![Graf hladiny a srážek](docs/graf.png)

## Data

| Soubor | Sloupce |
|---|---|
| `docs/data/horovice.csv` | `cas_utc, hladina_cm, prutok_m3s, teplota_c` |
| `docs/data/srazky.csv` | `cas_utc, stanice, srazka_mm` (úhrn za hodinu končící v `cas_utc`) |

Časy jsou v UTC. Jde o provozní, neověřená data ČHMÚ.

## Ruční spuštění

Actions → *Sběr dat ČHMÚ* → *Run workflow*. Pole *backfill* doplní historii
za zadaný počet dní (ČHMÚ drží hladiny zhruba od začátku roku, srážky po
měsících). První běh doplní historii automaticky.

Lokálně: `python scripts/fetch.py` a `python scripts/plot.py` (potřebuje `matplotlib`).
