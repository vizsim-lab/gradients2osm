# gradients2osm

Steigungen für jeden OSM-Weg aus amtlichen Höhenmodellen: mittlere und Netto-Steigung, steilstes Stück, Auf- und Abstieg und eine Unsicherheit. Grundlage sind die Terrain-Kacheln von [Mapterhorn](https://mapterhorn.com), in Deutschland das DGM1 der Länder, oder ein eigenes GeoTIFF. Heraus kommen CSV, GeoParquet und Kacheln für eine Webkarte; die ganze Kette läuft in GitHub Actions.

**Karte:** https://vizsim-lab.github.io/gradients2osm/ zeigt Berlin und die Benchmark-Städte mit allen Glättungs-Varianten (Kartenmenü → „Datensatz“, z. B. [Stuttgart](https://vizsim-lab.github.io/gradients2osm/?datensatz=stuttgart_benchmark)).

## Schnellstart

```bash
uv sync

# Straßen und Brücken aus dem OSM-Extrakt
osmium tags-filter input/berlin-latest.osm.pbf w/highway w/bridge w/man_made=bridge \
    -o input/berlin-highways.osm.pbf

# Steigungen mit Mapterhorn z14 (lädt nur die nötigen Kacheln)
uv run python way_gradients.py --pbf input/berlin-highways.osm.pbf \
    --dem mapterhorn --dem-zoom 14 --target-crs EPSG:25833 \
    --out output/berlin.csv --out-parquet output/berlin.parquet

# Kacheln für die Karte (MLT)
viz/preprocessing/build_pmtiles.sh output/berlin.parquet berlin_v03
```

## Ergebnis

Eine Zeile je OSM-Way, mit `osm_id` zum Joinen. Die wichtigsten Spalten:

| Spalte | Bedeutung |
| --- | --- |
| `gradient_wh_pct` | mittlere \|Steigung\| in %, robust geglättet: zum Einfärben, Auswerten, Routen |
| `grade_wh_net_pct` | Netto-Steigung mit Vorzeichen in Way-Richtung (positiv = bergauf) |
| `max_grade_wh_pct` | steilste 50 m |
| `elevation_gain_wh_m`, `elevation_loss_wh_m` | Auf- und Abstieg in Metern |
| `grade_uncert_pct` | Unsicherheit der Steigung (±, Prozentpunkte) |
| `is_bridge_or_tunnel`, `underpass_kind` | Bauwerk bzw. Weg unter einer Brücke |

Alle Spalten, Sonderfälle, Höhenquellen und CLI-Optionen: [docs/referenz.md](docs/referenz.md).

## Wie gerechnet wird

1. **Abtasten:** Höhe alle 5 m entlang jedes Ways aus dem DGM (z14, bilinear).
2. **Maskieren:** die 15 m vor Brückenenden und das Stück unter Brücken, wo das DGM nicht die Straße zeigt.
3. **Glätten:** Hauptverfahren ist **Robust**. Es glättet jeden Way für sich (Whittaker, Glättungslänge 80 m), verankert kurze Ways an den Höhen ihrer Kreuzungen und führt Brücken, Tunnel, kurze Zufahrten und Wege unter Brücken gerade zwischen ihren Nachbarn. Kurze Wege, die für ihre Straßenklasse unmöglich steil wären, laufen ebenso zwischen ihren Nachbarn oder bleiben ohne Wert.
4. **Kennzahlen** aus dem geglätteten Profil, die Unsicherheit zusätzlich aus seitlich versetzten Profilen.

Zum Vergleich rechnet der Benchmark weitere Verfahren mit, vor allem **Netz mit Krümmung**: dieselbe Glättung, aber in einer einzigen Rechnung über das ganze Netz, sodass jede Kreuzung genau eine Höhe hat. Im Testgebiet mit bekannter Wahrheit trifft sie die Steigungen etwa doppelt so genau wie Robust und ist Favorit für das nächste Hauptverfahren. Ihre Schwäche sind echte kurze Senken an Unterführungen.

Mehr dazu: [docs/methodik.md](docs/methodik.md) (Robust, Brücken, Unterführungen, Unsicherheit, OSM-Prüfung) und [docs/glaettung.md](docs/glaettung.md) (alle Verfahren, Bewertung, aktuelle Zahlen).

## GitHub Actions

| Workflow | Zweck |
| --- | --- |
| Steigungen rechnen | Bundesländer rechnen, Kacheln bauen, optional nach B2 oder auf die Karte |
| Benchmark | Berlin (flach) und Stuttgart (hügelig) mit allen Glättungs-Verfahren; per PR-Label `benchmark` bzw. `benchmark-stuttgart` |
| Karte veröffentlichen | Viz plus Kacheln auf GitHub Pages, nach jedem Benchmark von selbst |
| Tests | bei jedem Push und PR |
| OSM-Vorrat, Mapterhorn-Ausschnitt nach B2 spiegeln | OSM-Extrakte der Benchmark-Städte im Cache von `main`, Mapterhorn-Spiegel in B2 |

Details, OSM-Vorrat und Einstellungen: [docs/workflows.md](docs/workflows.md). Zur Karte selbst: [docs/viz.md](docs/viz.md).

## Entwicklung

```bash
uv run pytest                      # Python-Tests mit synthetischen Daten
node --test viz/tests/*.test.mjs   # JS-Logik der Karte
```

| Datei | Zweck |
| --- | --- |
| `way_gradients.py` | die Pipeline: OSM und DGM → Steigungen |
| `network_smoothing.py` | Netz-Varianten und weitere Vergleichsverfahren |
| `compare_variants.py`, `find_outliers.py` | Läufe vergleichen, Rangliste, Ausreißer mit OSM-Links |
| `synthetic_benchmark.py` | Testgebiet mit bekannter Wahrheit |
| `analysis_export.py`, `osm_checks.py` | Analyse-Datei und OSM-Prüfung für die Karte |
| `analyze_gradients.py` | Plausibilitäts-Check einer CSV |
| `pipeline/` | Helfer für die Workflows |
| `viz/` | Webkarte (MapLibre, ohne Build) |

## Lizenz und Daten

OSM-Daten unter ODbL. Höhendaten je nach Quelle: Mapterhorn listet alle unter [mapterhorn.com/attribution](https://mapterhorn.com/attribution) (für Deutschland u. a. dl-de/by-2-0, dl-de/zero-2-0, CC BY 4.0); Sonny-DTMs stehen unter CC BY 4.0.
