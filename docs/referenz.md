# Referenz: Spalten, Optionen, Höhenquellen

[← README](../README.md)

## Ausgabe

`way_gradients.py` schreibt immer eine CSV (`--out`). Zusätzlich gibt es GeoParquet (`--out-parquet`, streamend, liest manby direkt) und FlatGeobuf (`--out-fgb`, für QGIS), beide mit Geometrie und OSM-Tags.

### Welche Spalte für was?

| Anwendung | Spalte |
| --- | --- |
| Einfärben, Auswertungen, Routing | `gradient_wh_pct` |
| Richtung zählt (bergauf/bergab) | `grade_wh_net_pct` |
| Steilstes Stück (Rad) | `max_grade_wh_pct` |
| Vergleich mit alten Auswertungen | `gradient_smooth_pct` / `gradient_abs_avg_pct` |
| Datenqualität prüfen | `grade_uncert_pct`, `noise_rms_m` |

### Alle Spalten

| Spalte | Beschreibung |
| --- | --- |
| `osm_id` | OSM-Way-ID, zum Joinen mit anderen OSM-Daten. |
| `length_m` | Länge in Metern, im metrischen Ziel-CRS (Default UTM32N). |
| `gradient_wh_pct` | **Robust:** mittlere \|Steigung\| des alle 5 m abgetasteten, in Metern geglätteten Profils. Brücken und Tunnel zwischen den Anschluss-Ways interpoliert. |
| `grade_wh_net_pct` | Netto-Steigung **mit Vorzeichen** in Way-Richtung (positiv = bergauf), aus den geglätteten Endhöhen. |
| `max_grade_wh_pct` | Steilste mittlere Steigung über `--wh-max-window-m` Meter (Default 50). |
| `elevation_gain_wh_m` / `elevation_loss_wh_m` | Auf- und Abstieg auf dem geglätteten Profil, mit Hysterese (`--gain-hysteresis-m`). |
| `noise_rms_m` | Streuung des Rohprofils um die Glättung: Hinweis auf DGM-Rauschen oder Fehllage der Geometrie. |
| `grade_uncert_pct` | **Unsicherheit** der robusten Steigung in Prozentpunkten (±), siehe [Methodik](methodik.md#unsicherheit). Leer bei interpolierten Brücken und Zufahrten. |
| `uncert_lateral_pct` | Anteil der Querempfindlichkeit an `grade_uncert_pct` (Diagnose, nicht in den Kacheln). |
| `is_anchored` | `1`, wenn ein kurzer Way an den Höhen seiner Nachbarn verankert oder als Brückenzufahrt interpoliert wurde. |
| `is_bridge_or_tunnel` | `1` bei `bridge`, `tunnel` oder `covered` (≠ `no`). Die klassischen Spalten sind dann 0. |
| `is_bridge_adjacent` | `1`, wenn der Way an einer Brücke oder einem Tunnel endet oder näher als `--wh-bridge-buffer-m` an einem Bauwerksende liegt. |
| `underpass_kind` | Der Way führt unter einer Brücke hindurch: `Bahn`, `Straße`, `Weg` oder `sonstige`. Leer, wenn er nur am Fußabdruck einer Brücke endet. |
| `underpass_m` | So viele Meter liegen unter einer Brücke (samt Puffer) und zählen nicht für die robuste Steigung. |
| `gradient_abs_avg_pct` | **Klassisch, roh:** längengewichtetes Mittel über \|dh\|/dl je Segment, also (gain + loss) / Länge. Empfindlich auf DGM-Rauschen. |
| `gradient_smooth_pct` | **Klassisch, Savitzky-Golay** über `--smooth-window` Samples an den OSM-Knoten. Das Fenster zählt Samples, nicht Meter: Dicht gemappte Ways werden kaum geglättet, Ways mit weniger Samples als das Fenster bekommen keinen Wert. |
| `gradient_endpoint_pct` | **Klassisch, Endpunkte:** \|h_Ende − h_Anfang\| / Länge. Rauschfest, blind für alles dazwischen. |
| `grade_endpoint_net_pct` | Dasselbe mit Vorzeichen in Way-Richtung, wie MATSim heute die Steigung aus den Höhen der Linkknoten rechnet. Vergleichswert für den Benchmark (`#endpunkt`). |
| `elevation_gain_m` / `elevation_loss_m` | Auf- und Abstieg auf dem Rohprofil der klassischen Metriken. |
| `slope_1..4_fwd/bwd_pct` | Längenanteile in den Klassen 2–4 / 4–6 / 6–10 / 10+ %, je Richtung, auf dem Savitzky-Golay-Profil. |
| `n_samples` | Zahl der Höhen-Samples der klassischen Metriken. |
| `is_implausible_grad` | `1`, falls `gradient_smooth_pct` über `--steep-flag-threshold` liegt (Default 30 %). |
| `<variante>_gradient_pct`, `_net_pct`, `_max_pct`, `_gain_m`, `_loss_m` | Nur mit `--varianten`: dieselben Kennzahlen je Glättungs-Variante, siehe [Glättungs-Verfahren](glaettung.md). |

### Sonderfälle

- **Mindestlänge** (`--min-length-m`, Default 15 m): Kürzere Ways bekommen keine Steigung.
- **Brücken, Tunnel, überdeckt:** klassische Spalten 0, robuste Spalten interpoliert.
- **Zu steil für die Straßenklasse:** kurze Ways über der Grenze ihrer Klasse laufen zwischen ihren Nachbarn oder bekommen keinen Wert, siehe [Methodik](methodik.md#zu-steil-für-die-straßenklasse).
- **`is_implausible_grad`** markiert nur (klassische Spalte über 30 %), gekappt wird nichts.
- **DGM-Lücken** (NoData, fehlende Kacheln) werden überbrückt; ganz ohne Daten bleibt der Way leer.

## Höhenquellen (`--dem`)

| Angabe | Quelle |
| --- | --- |
| `mapterhorn` | Mapterhorn direkt (`https://download.mapterhorn.com/`, HTTP-Range-Requests) |
| `mapterhorn:https://…/` | eigener Spiegel im Mapterhorn-Layout, z. B. im B2-Bucket |
| `mapterhorn:input/dem/` | lokaler Ordner mit `6-x-y.pmtiles`, etwa aus `pmtiles extract` (so rechnen die Workflows) |
| `input/ausschnitt.pmtiles` | ein einzelnes Terrarium-PMTiles |
| `input/dtm.tif` | GeoTIFF über rasterio (bilinear oder `--sample-method nearest`), z. B. Sonny LiDAR DTM, Copernicus GLO-30 |

Mapterhorn legt z0–12 in `planet.pmtiles` und z13+ in Teilarchiven je z6-Kachel (`6-x-y.pmtiles`) ab. Die Höhen sind je Zoomstufe gerundet:

| Zoom | Pixel (Berlin) | Höhenraster |
| --- | --- | --- |
| 13 | ~5,8 m | 25 cm |
| 14 | ~2,9 m | 12,5 cm |
| 15 | ~1,5 m | 6,25 cm |

Allein die Rundung erzeugt auf z13 bei 10 m Abstand rund 1 % Steigungsrauschen, auf z14 die Hälfte. **Default ist daher z14**; fehlt eine Kachel, wird auf die nächstniedrigere Stufe ausgewichen. Für größere Regionen lohnt es sich, den Ausschnitt vorher lokal zu ziehen (`pipeline/mapterhorn_archives.py`, `pipeline/extract_dem.sh`). Lizenzen: [mapterhorn.com/attribution](https://mapterhorn.com/attribution); die meisten Länder verlangen Namensnennung.

## CLI-Optionen

| Flag | Default | Beschreibung |
| --- | --- | --- |
| `--pbf` | *Pflicht* | Eingabe-OSM-PBF, vorher mit `osmium tags-filter … w/highway w/bridge w/man_made=bridge` filtern (die Brücken braucht die Erkennung von Unterführungen). |
| `--dem` | *Pflicht* | Höhenquelle, siehe oben. |
| `--dem-zoom` | `14` | Zoomstufe für PMTiles-Quellen. |
| `--dem-cache-tiles` | `768` | Dekodierte DGM-Kacheln im Speicher je Prozess (je ~1 MiB). |
| `--workers` | `0` | Prozesse fürs Rechnen; `0` = alle Kerne, `1` = alles im eigenen Prozess. |
| `--varianten` | — | Glättungs-Varianten zum Vergleich, kommagetrennt (siehe [Glättungs-Verfahren](glaettung.md)). |
| `--network-tile-km` | `10` | Netz-Varianten in quadratischen Kacheln dieser Größe rechnen, verteilt auf die Prozesse (`0` = ganzes Netz in einem Stück). |
| `--network-overlap-m` | `500` | Überlappung der Kacheln; die Glättung reicht nur einige zehn Meter weit. |
| `--network-tile-check` | aus | Netz-Varianten zusätzlich in einem Stück rechnen und die Abweichung zu den Kacheln ins Log schreiben. |
| `--out` | *Pflicht* | Ziel-CSV. |
| `--out-parquet` | — | GeoParquet (WKB, GeoParquet 1.1), streamend geschrieben. |
| `--out-fgb` | — | FlatGeobuf (hält alle Records im Speicher). |
| `--target-crs` | `EPSG:25832` | Metrisches CRS (für Ostdeutschland `EPSG:25833`). |
| `--resample-m` | `25` | Größter Stützpunktabstand der klassischen Metriken. |
| `--simplify-m` | `0` | Douglas-Peucker-Toleranz für die Geo-Ausgaben (ändert die Höhen nicht). |
| `--sample-method` | `bilinear` | Nur GeoTIFF: `bilinear` oder `nearest`. |
| `--min-length-m` | `15` | Mindestlänge für Steigungswerte. |
| `--smooth-window` / `--smooth-polyorder` | `5` / `2` | Savitzky-Golay (klassisch). |
| `--steep-flag-threshold` | `30` | Schwelle für `is_implausible_grad`. |
| `--wh-spacing-m` | `5` | Robust: Abtastabstand in Metern. |
| `--wh-cutoff-m` | `80` | Robust: Glättungslänge (Grenzwellenlänge) in Metern. |
| `--wh-bridge-buffer-m` | `15` | Robust: so viele Meter an Brückenanschlüssen ignorieren, abzüglich des Abstands zum nächsten Bauwerksende. |
| `--wh-max-window-m` | `50` | Fensterlänge für `max_grade_wh_pct`. |
| `--gain-hysteresis-m` | `0.5` | Hysterese für `elevation_gain/loss_wh_m`. |
| `--wh-anchor-max-len-m` | `80` | Netzkontext: Ways kürzer als dies an Nachbarhöhen verankern (`0` = aus). |
| `--wh-anchor-radius-m` | `25` | Netzkontext: Radius um Kreuzungen für die Höhenschätzung. |
| `--wh-anchor-gain` / `--wh-anchor-max-weight` | `2` / `20` | Netzkontext: Ankergewicht = gain × stützende Samples, gedeckelt. |
| `--wh-anchor-min-support` | `3` | Netzkontext: Mindestzahl stützender Samples der Nachbarn. |
| `--wh-approach-max-len-m` | `40` | Kürzere Ways an Brücken und Tunneln wie das Bauwerk interpolieren (`0` = aus). |
| `--wh-approach-layer-max-len-m` | `120` | Dasselbe für Zufahrten mit `layer` > 0. |
| `--wh-structure-max-grade-pct` | `10` | Interpolierte Bauwerke und Zufahrten steiler als dies gelten als unplausibel: Brücken bekommen keinen Wert, Zufahrten behalten ihr eigenes Profil. |
| `--wh-class-max-grade` | `motorway=8,trunk=8,primary=12,secondary=12,tertiary=18` | Höchste plausible Steigung je Straßenklasse in % für kurze Ways; Rampen (`_link`) wie ihre Klasse, außer sie haben einen eigenen Eintrag (z. B. `motorway_link=10`). Darüber gerade zwischen den Nachbarn, sonst kein Wert (leer = aus). |
| `--wh-class-check-max-len-m` | `100` | Die Grenze je Straßenklasse gilt für Ways kürzer als dies. |
| `--wh-bridge-uncert-max-pct` | `2.5` | Kurze Ways an einer Brücke mit mindestens dieser Unsicherheit laufen gerade zwischen ihren Nachbarn, wenn das flacher ist. |
| `--uncert-lateral-m` | `3` | Unsicherheit: Profile so weit links und rechts versetzt abtasten (`0` = nur Länge und Streuung). |
| `--uncert-dem-sigma-m` | `0.1` | Unsicherheit: Grundgenauigkeit des DGM zwischen nahen Punkten in Metern. |
| `--unterfuehrungen` | `an` | Straßen unter Brücken erkennen und das Stück unter dem Deck aus dem Profil nehmen (`aus` = abgeschaltet). |
| `--unterfuehrung-puffer-m` | `5` | Unterführungen: so viele Meter vor und hinter dem Deck zusätzlich ignorieren. |
| `--diagnose-json` | — | OSM-Prüfung als JSON schreiben, siehe [Methodik](methodik.md#osm-prüfung). |
| `--rohprofil-bis-m` | `0` | Diagnose: für Ways kürzer als dies die Rohhöhen in die GeoParquet-Spalte `rohprofil` schreiben; `find_outliers.py` zeigt sie als Mini-Diagramm. |
