# GitHub Actions

[← README](../README.md)

| Workflow | Zweck | Start |
| --- | --- | --- |
| **Steigungen rechnen** (`gradients.yml`) | Je Region (Bundesland, `pipeline/regions.json`): OSM-Extrakt → Mapterhorn-Ausschnitt → `way_gradients.py` → GeoParquet. Danach zusammenführen, Grenz-Duplikate entfernen, MLT-Kacheln und Analyse-Datei bauen, optional nach B2 (`publish`) oder auf die Karte (`pages`). | von Hand (Regionen, Zoom, Name, Varianten); monatlich alle Länder mit Upload |
| **Benchmark** (`benchmark.yml`) | Eine Stadt mit allen Glättungs-Verfahren auf z13/z14/z15 (`pipeline/benchmark_staedte.json`: Berlin flach, Stuttgart hügelig), dazu Testgebiet, Ausreißer und OSM-Prüfung. Bericht als Job-Summary und PR-Kommentar, Kacheln als Artefakt (14 Tage). | von Hand (Stadt) oder per PR-Label `benchmark` (Berlin), `benchmark-stuttgart`; Label `gegenprobe` rechnet z14 zusätzlich mit einem Prozess |
| **Karte veröffentlichen** (`pages.yml`) | Viz aus `main` plus Kacheln auf GitHub Pages. | nach jedem erfolgreichen Benchmark, wenn sich die Viz auf `main` ändert, aus „Steigungen rechnen“ mit `pages`, von Hand |
| **Tests** (`tests.yml`) | Unit- und End-to-end-Tests mit synthetischen Daten, inklusive manby-Build. | jeder Push und PR |
| **OSM-Vorrat** (`osm-cache.yml`) | Hält die Extrakte aller Benchmark-Städte im Cache von `main` aktuell. Nur diesen Vorrat können alle Pull Requests lesen; ohne ihn hängen die Benchmarks davon ab, ob Geofabrik gerade erreichbar ist. | montags, wenn sich Städte oder Filter auf `main` ändern, von Hand |
| **Mapterhorn-Ausschnitt nach B2 spiegeln** (`mirror-mapterhorn.yml`) | Kopiert einen Mapterhorn-Ausschnitt (Default Deutschland, z13–14) in den B2-Bucket. Erst mit `dry_run` die Größen ansehen. | von Hand |

## Karte veröffentlichen

`pipeline/pages_collect.py` stellt die Kacheln zusammen:

- **Hauptdatensatz:** die Kacheln des Laufs von „Steigungen rechnen“, der den Workflow aufruft. Sonst bleibt der bisher veröffentlichte.
- **Benchmark-Städte:** je Stadt die Kacheln des jüngsten erfolgreichen Benchmarks aus diesem Repository (nicht aus Forks), mit allen Varianten und Analyse-Datei. „Jüngster“ heißt zuletzt gestartet, so zählt auch ein Lauf, der erst nach „Re-run“ geklappt hat.
- **Abgelaufene Artefakte** (Hauptlauf nach 7, Benchmark nach 14 Tagen) löschen nichts: Was online ist und kein neueres Artefakt hat, liest das Skript von der Seite und übernimmt es.

Es schreibt `data/datasets.json` (alle Datensätze mit Label, Stand, Lauf, PR, Ausdehnung) und `data/regions.json` (Hauptdatensatz). Die Job-Summary verlinkt jeden Datensatz.

Dazu kommt `data/config.json` mit Einstellungen der Karte. Ist die Variable `MAPTILER_KEY` gesetzt, steht MapTiler unter „Höhenmodell“ zur Wahl ([viz.md](viz.md#was-die-karte-zeigt)).

## Benchmark am Pull Request

- **Ein neues Label rechnet nur seine Stadt,** ein Push auf den PR alle Städte, deren Label gesetzt ist.
- **Stand von `main`:** Gerechnet wird der Merge-Stand des PRs mit `main`. Den erneuert GitHub nach einem Merge auf `main` nicht zuverlässig: Am 13.12.2026 rechnete der Stuttgart-Lauf von #23 noch ohne das kurz davor gemergte #24. Soll ein Lauf das neue `main` enthalten, den PR vorher neu pushen, etwa auf `main` umsetzen.

## OSM-Vorrat

Der gefilterte Extrakt je Region (Straßen und alle Brücken) bleibt im Actions-Cache (`.github/actions/osm-extrakt`, `pipeline/osm_extract.sh`).

- **Neu geladen** wird erst, wenn er älter als 7 Tage ist (Variable `OSM_MAX_TAGE`), wenn es keinen gibt, oder mit dem Schalter `osm_frisch`, etwa nach eigenen Korrekturen in OSM.
- **Ist Geofabrik nicht erreichbar,** bleibt es beim älteren Vorrat (mit Warnung). Der OSM-Stand steht in der Run-Übersicht.
- **Lebensdauer:** GitHub löscht Caches, die 7 Tage nicht benutzt wurden. Der Vorrat einer Region lebt also eine Woche über ihren letzten Lauf hinaus.
- **Sichtbarkeit:** Einen Cache, den ein Pull Request anlegt, sieht nur dieser Pull Request. Für alle nutzbar ist nur der Vorrat auf `main`: aus „Steigungen rechnen“ für die Bundesländer und aus „OSM-Vorrat“ für die Benchmark-Städte.
- **Ersatzquellen** je Stadt im Feld `ersatz` von `pipeline/benchmark_staedte.json`. Die Adressen bei openstreetmap.fr antworteten im Dezember 2026 mit 404 und sind entfernt.

## Einstellungen

Settings → Secrets and variables → Actions:

| Name | Art | Zweck |
| --- | --- | --- |
| `B2_APPLICATION_KEY_ID`, `B2_APPLICATION_KEY` | Secret | nur für Upload und Spiegel nach B2 |
| `B2_BUCKET_NAME` | Variable | Ziel-Bucket (Default `gradients2osm`) |
| `DEM_BASE` | Variable | Mapterhorn-Spiegel, sobald er steht, z. B. `https://tiles.vizsim.de/file/gradients2osm/mapterhorn/` |
| `OSM_MAX_TAGE` | Variable | so alt darf der OSM-Vorrat werden (Default 7) |
| `SONNY_DTM_URL` | Variable | optional, für den Vergleich mit dem Sonny-DTM im Berlin-Benchmark |
| `MAPTILER_KEY` | Variable | optional, MapTiler als Höhenmodell in der Karte. Bewusst kein Secret: Der Schlüssel steht für jeden Besucher sichtbar im Browser. Bei MapTiler auf die Adresse der Seite beschränken (Allowed HTTP origins). |

GitHub Pages: Settings → Pages → Source „GitHub Actions“.

## Grenzen

Die Runner für öffentliche Repos haben 4 vCPU, 16 GB RAM und 14 GB SSD bei höchstens 6 h je Job. Jede Region läuft in einem eigenen Job und zieht nur ihren DGM-Ausschnitt; Zwischenergebnisse wandern als Artefakte (3 Tage) zum Kachel-Job. Glättungs-Varianten (`varianten`) halten alle Profile im Speicher und sind nur für kleine Regionen gedacht.
