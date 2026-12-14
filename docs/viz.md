# Karte (viz/)

[← README](../README.md)

Die Webkarte liegt in `viz/`: MapLibre GL JS mit PMTiles, ohne Build-Schritt. Online: https://vizsim-lab.github.io/gradients2osm/

## Kacheln bauen

`viz/preprocessing/build_pmtiles.sh <input.parquet|.fgb> [name]` ruft [manby](https://github.com/birkskyum/manby) auf und schreibt MapLibre Tiles (MLT) nach `viz/data/<name>.mlt.pmtiles` (Details in [viz/preprocessing/MLT.md](../viz/preprocessing/MLT.md)). `upload_pmtiles.sh` lädt sie in den B2-Bucket ([B2-UPLOAD.md](../viz/preprocessing/B2-UPLOAD.md)).

## Was die Karte zeigt

- **Karte färben nach:** Robust (`gradient_wh_pct`, Standard bei neuen Kacheln), Endpunkt, Mittel \|abs\|, Geglättet, dazu die Varianten der Kacheln. Unter der Auswahl steht zu jedem Verfahren eine kurze Methodik. Dieselbe Wahl trifft ein Klick in die Liste „Steigung je Verfahren“ beim gewählten Weg; dort trägt das Verfahren der Karte die Marke „Karte“.
- **Varianten:** Tragen die Kacheln Glättungs-Varianten (`--varianten`), stehen sie unter „Karte färben nach“ in der Gruppe „Varianten zum Vergleich“. Die Viz liest sie aus den Feldern im PMTiles-Header; beim Überfahren listet das Panel die Werte aller Varianten.
- **Ohne Wert** sind Ways grau statt 0 %. **Unsicher** (`grade_uncert_pct` ab 2 pp, `UNCERTAIN_MIN_PCT` in `viz/js/state/appState.js`) sind gestrichelt und blasser; in der Legende auch ausblendbar.
- **Höhenprofil:** Überfahren zeigt das Profil, Klick pinnt den Weg, Strg+Klick hängt weitere an eine Route. Das Live-Profil nutzt Mapterhorn z14 wie die Pipeline, solange im Kartenmenü kein anderes Höhenmodell gewählt ist. Was die Pipeline ohne DGM gerechnet hat (unter Brücken, am Brückenanschluss, interpolierte Zufahrten; Spalte `dem_masked_iv`), ist grau schraffiert.
- **Höhenmodell** (Kartenmenü, oder `?hoehenmodell=aws`): gilt für Geländerelief, 3D-Oberfläche und Live-Profil, nicht für die Steigungen in den Kacheln. Zur Wahl stehen
  - *Mapterhorn* (Voreinstellung): in Deutschland die Laserscan-Geländemodelle der Länder, sonst Copernicus GLO-30. Live-Profil auf z14 wie die Pipeline.
  - *AWS Terrain Tiles* (`aws`, Terrarium, ohne Schlüssel): in Deutschland ab Zoom 10 SRTM von 2000, rund 30 m, ein Oberflächenmodell aus Radar-Satellitendaten. Live-Profil auf z13.
  - *MapTiler Terrain* (`maptiler`, Terrain-RGB): nur, wenn `data/config.json` einen Schlüssel trägt (Repository-Variable `MAPTILER_KEY`, siehe [workflows.md](workflows.md#karte-veröffentlichen)). Rund 30 m, in einigen europäischen Ländern 5 m. Der kostenlose Tarif ist auf nicht-kommerzielle Nutzung und ein Anfragekontingent begrenzt; Live-Profil auf z12.
  - Neue Modelle kommen nach `viz/js/elevation/demSources.js` (Kachel-URL, Kodierung, Kachelgröße, Zoom fürs Profil, Quellenangabe).
- **Analyse** (Akkordeon oben im Panel) zum Aufspüren systematischer Fehler:
  - *Steilste kurze:* die 15 steilsten kurzen Wege in der gewählten Kenngröße, mit Fehlerbildern als Filter (unter Bahnbrücke, unter anderer Brücke, an Brücke/Tunnel, unsicher, verankert …).
  - *Größte Abweichung:* wo zwei Kenngrößen oder Varianten am weitesten auseinanderliegen.
  - *OSM-Prüfung:* Kreuzungen ohne Knoten, Höhensprünge, zu steile Bauwerke und kurze Wege, die für ihre Straßenklasse zu steil wären, mit Link auf openstreetmap.org.
  - Bereich *Kartenausschnitt* oder *ganze Region* (wenn neben den Kacheln eine `<name>.analyse.json` liegt). Ein Klick zoomt hin und pinnt den Weg; ‹ › gehen durch die Liste.
  - Im Ausschnitt folgt die Liste der Karte, bis ein Eintrag angeklickt wird; ↻ holt den aktuellen Ausschnitt. Unter Zoom 13 fehlen kleinere Straßen in den Kacheln.
- **Handy:** Das Panel ist ein Bottom-Sheet; unten bleibt „Karte färben nach“ stehen, Legende und Filter klappen hinter einem Knopf auf, die Kartenauswahl sitzt oben links.

## Datensätze und URL-Parameter

- **Datensatz** (Kartenmenü, oder `?datensatz=<id>`): Die veröffentlichte Seite trägt den Hauptlauf und je Benchmark-Stadt die jüngsten Kacheln mit allen Varianten, z. B. `?datensatz=stuttgart_benchmark`. Die Liste steht in `data/datasets.json`.
- **`?pmtiles=<url>`** (auch mehrere, kommagetrennt) zeigt beliebige Archive. Ohne Schema wird erst `viz/data/`, dann der Bucket gefragt.
- **`#zoom/lat/lon`** setzt die Position. Ohne Position springt die Karte auf die Ausdehnung des Datensatzes, wenn er nicht um Berlin liegt.
- Ohne `data/datasets.json` und `data/regions.json` lädt die Viz die alten Länder-Kacheln (`DEFAULT_GRADIENT_REGIONS` in `viz/js/map/initMap.js`) aus dem Bucket.

## Veröffentlichen

- **GitHub Pages** (Settings → Pages → Source „GitHub Actions“): Der Workflow „Karte veröffentlichen“ baut die Seite aus der Viz auf `main` plus Kacheln, siehe [workflows.md](workflows.md#karte-veröffentlichen). Höchstens 1 GB, also für Städte und kleine Länder.
- **B2** (ganz Deutschland): „Steigungen rechnen“ mit `publish` lädt das Tileset in den Bucket, die Viz holt es über `tiles.vizsim.de`. Die CORS-Regeln des Buckets müssen die Domain der Viz erlauben.

## Tests

`node --test viz/tests/*.test.mjs` prüft die reine JS-Logik (Analyse) ohne Browser und ohne Pakete.
