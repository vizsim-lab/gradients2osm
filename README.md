# gradients2osm

Berechnet pro OSM-Way Steigungs-Metriken sowie Elevation Gain und Loss aus einem Höhenmodell – entweder einem GeoTIFF (z. B. Sonny LiDAR DTM, Copernicus GLO-30) oder den Terrain-PMTiles von [Mapterhorn](https://mapterhorn.com), die für Deutschland auf den amtlichen DGM1 (1 m) der Länder beruhen.

Neben den drei klassischen Metriken gibt es eine **robuste Whittaker-Variante**: gleichmäßig in Metern abgetastet, in Metern geglättet, mit interpolierten Brücken und Tunneln. Ausgabe als CSV, GeoParquet und optional FlatGeobuf; die Kacheln für die Viz baut [manby](https://github.com/birkskyum/manby) direkt als MapLibre Tiles. Die ganze Kette läuft in GitHub Actions (siehe unten).

## Schnellstart

```bash
uv sync

# Berlin mit Mapterhorn z14 (liest nur die nötigen Kacheln per Range-Request)
osmium tags-filter input/berlin-latest.osm.pbf w/highway w/bridge w/man_made=bridge -o input/berlin-highways.osm.pbf
uv run python way_gradients.py \
    --pbf input/berlin-highways.osm.pbf \
    --dem mapterhorn --dem-zoom 14 \
    --target-crs EPSG:25833 \
    --out output/berlin_gradients.csv \
    --out-parquet output/berlin_gradients.parquet

# Kacheln für die Viz (MLT, ein Schritt)
viz/preprocessing/build_pmtiles.sh output/berlin_gradients.parquet berlin_v03
```

Für größere Regionen lohnt es sich, den Mapterhorn-Ausschnitt vorher lokal zu ziehen (`pmtiles extract`, siehe `pipeline/mapterhorn_archives.py`) und mit `--dem mapterhorn:input/dem/` zu rechnen – so macht es auch der Actions-Workflow.

## Was rauskommt

Das Tool schreibt immer eine CSV mit den Höhenmetriken und kann zusätzlich GeoParquet (`--out-parquet`, streamend) und FlatGeobuf (`--out-fgb`, für QGIS) mit Geometrie und OSM-Tags ausgeben.

### CSV-Spalten

| Spalte | Beschreibung |
| --- | --- |
| `osm_id` | OSM-Way-ID, zum Joinen mit anderen OSM-Daten. |
| `length_m` | Länge des Ways in Metern, berechnet im metrischen Ziel-CRS (Default UTM32N). |
| `gradient_abs_avg_pct` | **Rohe** durchschnittliche absolute Steigung in Prozent: längengewichtetes Mittel über `\|dh\|/dl` pro Segment, mathematisch `(gain + loss) / length`. **Empfindlich auf DEM-Rauschen.** |
| `gradient_smooth_pct` | **Savitzky-Golay-geglättete** Steigung (Fenster `--smooth-window` Samples auf den OSM-Knoten). Achtung: das Fenster zählt Samples, nicht Meter – dicht gemappte Ways werden kaum geglättet; Ways mit weniger Samples als das Fenster (kurz, wenige Knoten) bekommen keinen Wert. |
| `gradient_endpoint_pct` | **Endpunkt-Steigung**: `\|h_letzter_valid - h_erster_valid\| / Wegstrecke × 100`. Rausch-robust, blind für alles dazwischen. |
| `elevation_gain_m` / `elevation_loss_m` | Aufsummierte positive/negative Höhendifferenz auf dem Roh-Profil. |
| `slope_1..4_fwd/bwd_pct` | Längengewichtete Anteile in den Klassen 2-4 / 4-6 / 6-10 / 10+ %, getrennt nach Richtung, auf dem Savitzky-Golay-Profil. |
| `n_samples` | Anzahl der Höhen-Samples der klassischen Metriken. |
| `is_bridge_or_tunnel` | `1` bei `bridge`, `tunnel` oder `covered` (≠ `no`). Klassische Spalten sind dann 0 (wie bisher). |
| `is_bridge_adjacent` | `1`, wenn der Way an einer Brücke/einem Tunnel endet oder näher als `--wh-bridge-buffer-m` an einem Brücken-/Tunnelende. |
| `is_implausible_grad` | `1` falls `gradient_smooth_pct > --steep-flag-threshold` (Default 30 %). |
| `gradient_wh_pct` | **Robust (Whittaker)**: mittlere \|Steigung\| des gleichmäßig abgetasteten, in Metern geglätteten Profils. Für Brücken/Tunnel zwischen den Anschluss-Ways interpoliert. |
| `grade_wh_net_pct` | Netto-Steigung **mit Vorzeichen** in Way-Richtung (positiv = bergauf), aus den geglätteten Endhöhen. |
| `max_grade_wh_pct` | Steilste mittlere Steigung über `--wh-max-window-m` Meter (Default 50). |
| `elevation_gain_wh_m` / `elevation_loss_wh_m` | Auf-/Abstieg auf dem geglätteten Profil mit Hysterese (`--gain-hysteresis-m`). |
| `noise_rms_m` | Streuung des Roh-Profils um die Glättung – Hinweis auf DEM-Rauschen oder Fehllage der Geometrie. |
| `is_anchored` | `1`, wenn ein kurzer Way an den Höhen seiner Nachbarn verankert oder als Brückenzufahrt interpoliert wurde (siehe Netzkontext). |
| `grade_uncert_pct` | **Unsicherheit** der robusten Steigung in Prozentpunkten (±): Querempfindlichkeit, Profilstreuung und Länge (siehe Methodik). Leer bei interpolierten Brücken und Zufahrten. |
| `underpass_kind` | Der Way führt unter einer Brücke hindurch: `Bahn`, `Straße`, `Weg` oder `sonstige` (siehe Unterführungen). Leer, wenn er nur am Fußabdruck einer Brücke endet. |
| `underpass_m` | So viele Meter des Ways liegen unter einer Brücke (samt Puffer) und zählen nicht für die robuste Steigung. |
| `uncert_lateral_pct` | Anteil der Querempfindlichkeit an `grade_uncert_pct` (nur zur Diagnose, nicht in den Kacheln). |

### Welche Spalte für was?

| Anwendung | Empfehlung |
| --- | --- |
| Einfärben, Auswertungen, Routing | `gradient_wh_pct` |
| Richtung zählt (bergauf/bergab) | `grade_wh_net_pct` |
| Steilstes Stück (Rad) | `max_grade_wh_pct` |
| Vergleich mit alten Auswertungen | `gradient_smooth_pct` / `gradient_abs_avg_pct` |
| Datenqualität prüfen | `grade_uncert_pct`, `noise_rms_m` |

`compare_variants.py` vergleicht die Metriken über mehrere Runs (DEM, Zoom, Glättung) und gegen OSM-`incline`-Tags. `find_outliers.py` listet kurze, steile Ways mit OSM-Links und Kategorien (Brückennähe, unter einer Brücke, service-Art, layer …); mit `--rohprofil-bis-m` gerechnet zeigt er die Rohhöhen aus dem DGM als Mini-Diagramm.

### Gates und Sonderfälle

- **Mindestlänge** (`--min-length-m`, Default 15 m): kürzere Ways bekommen keine Gradient-Werte.
- **Brücken/Tunnel/überdeckt**: klassische Spalten 0 (kompatibel), Whittaker-Spalten interpoliert (siehe Methodik).
- **Implausibel steile Ways** werden nicht gekappt, nur markiert.
- **DEM-Lücken** (NoData, fehlende Kacheln): in beiden Verfahren überbrückt; komplett ohne Daten bleibt der Way leer.

## Höhenquellen (`--dem`)

| Angabe | Quelle |
| --- | --- |
| `input/dtm.tif` | GeoTIFF über rasterio (bilinear oder `--sample-method nearest`) |
| `mapterhorn` | Mapterhorn direkt (`https://download.mapterhorn.com/`, HTTP-Range-Requests) |
| `mapterhorn:https://…/` | eigener Mirror im Mapterhorn-Layout, z. B. im B2-Bucket |
| `mapterhorn:input/dem/` | lokaler Ordner mit `6-x-y.pmtiles` (z. B. aus `pmtiles extract`) |
| `input/ausschnitt.pmtiles` | ein einzelnes Terrarium-PMTiles |

Mapterhorn legt z0–12 in `planet.pmtiles` und z13+ in Teilarchiven pro z6-Kachel (`6-x-y.pmtiles`) ab. Die Höhen sind je Zoomstufe gerundet:

| Zoom | Pixel (Berlin) | Höhenraster |
| --- | --- | --- |
| 13 | ~5,8 m | 25 cm |
| 14 | ~2,9 m | 12,5 cm |
| 15 | ~1,5 m | 6,25 cm |

Allein die Rundung erzeugt auf z13 bei 10 m Abstand rund 1 % Steigungsrauschen, auf z14 die Hälfte. **Default ist daher z14**; fehlt eine Kachel, wird auf die nächstniedrigere Stufe ausgewichen. Lizenzen: [mapterhorn.com/attribution](https://mapterhorn.com/attribution) – die meisten Länder verlangen Namensnennung.

## CLI-Optionen

| Flag | Default | Beschreibung |
| --- | --- | --- |
| `--pbf` | *required* | Eingabe-OSM-PBF (vorher mit `osmium tags-filter … w/highway w/bridge w/man_made=bridge` filtern; die Brücken braucht die Erkennung von Unterführungen). |
| `--dem` | *required* | Höhenquelle, siehe oben. |
| `--dem-zoom` | `14` | Zoomstufe für PMTiles-Quellen. |
| `--dem-cache-tiles` | `768` | Dekodierte DEM-Kacheln im Speicher, pro Prozess (je ~1 MiB). |
| `--workers` | `0` | Prozesse fürs Rechnen; `0` = alle verfügbaren Kerne, `1` = alles im eigenen Prozess. |
| `--varianten` | — | Zusätzliche Glättungs-Verfahren zum Vergleich, kommagetrennt (siehe unten). |
| `--out` | *required* | Ziel-CSV. |
| `--out-parquet` | — | GeoParquet (WKB, GeoParquet 1.1), streamend geschrieben; liest manby direkt. |
| `--out-fgb` | — | FlatGeobuf für QGIS (hält alle Records im Speicher). |
| `--target-crs` | `EPSG:25832` | Metrisches CRS (für Ostdeutschland `EPSG:25833`). |
| `--resample-m` | `25` | Maximaler Stützpunktabstand der klassischen Metriken. |
| `--simplify-m` | `0` | Douglas-Peucker-Toleranz für die Geo-Ausgaben (beeinflusst die Höhen nicht). |
| `--sample-method` | `bilinear` | Nur GeoTIFF: `bilinear` oder `nearest`. |
| `--min-length-m` | `15` | Mindestlänge für Gradient-Werte. |
| `--smooth-window` / `--smooth-polyorder` | `5` / `2` | Savitzky-Golay (klassisch). |
| `--steep-flag-threshold` | `30` | Schwelle für `is_implausible_grad`. |
| `--wh-spacing-m` | `5` | Whittaker: Abtastabstand in Metern. |
| `--wh-cutoff-m` | `80` | Whittaker: Glättungslänge (Grenzwellenlänge) in Metern. |
| `--wh-bridge-buffer-m` | `15` | Whittaker: so viele Meter an Brückenanschlüssen ignorieren, abzüglich des Abstands zum nächsten Brücken-/Tunnelende. |
| `--wh-max-window-m` | `50` | Fensterlänge für `max_grade_wh_pct`. |
| `--gain-hysteresis-m` | `0.5` | Hysterese für `elevation_gain/loss_wh_m`. |
| `--wh-anchor-max-len-m` | `80` | Netzkontext: Ways kürzer als dies an Nachbarhöhen verankern (`0` = aus). |
| `--wh-anchor-radius-m` | `25` | Netzkontext: Radius um Kreuzungen für die Höhenschätzung. |
| `--wh-anchor-gain` / `--wh-anchor-max-weight` | `2` / `20` | Netzkontext: Ankergewicht = gain × stützende Samples, gedeckelt. |
| `--wh-anchor-min-support` | `3` | Netzkontext: Mindestzahl stützender Samples der Nachbarn. |
| `--wh-approach-max-len-m` | `40` | Kürzere Ways an Brücken/Tunneln wie das Bauwerk interpolieren (`0` = aus). |
| `--wh-approach-layer-max-len-m` | `120` | Dasselbe für Zufahrten mit `layer` > 0. |
| `--wh-structure-max-grade-pct` | `10` | Interpolierte Brücken/Zufahrten steiler als dies gelten als unplausibel: Brücken bekommen keinen Wert, Zufahrten behalten ihr eigenes Profil. |
| `--uncert-lateral-m` | `3` | Unsicherheit: Profile so weit links und rechts parallel versetzt abtasten (`0` = nur Länge und Streuung). |
| `--uncert-dem-sigma-m` | `0.1` | Unsicherheit: Grundgenauigkeit des DGM zwischen nahen Punkten in Metern. |
| `--unterfuehrungen` | `an` | Straßen unter Brücken erkennen und das Stück unter dem Deck aus dem Profil nehmen (`aus` = wie bisher). |
| `--unterfuehrung-puffer-m` | `5` | Unterführungen: so viele Meter vor und hinter dem Brückendeck zusätzlich ignorieren (Widerlager, Dammschultern). |
| `--diagnose-json` | — | OSM-Prüfung als JSON schreiben: Kreuzungen ohne gemeinsamen Knoten, Höhensprünge an Knoten, zu steile Brücken/Tunnel (siehe OSM-Prüfung). |
| `--rohprofil-bis-m` | `0` | Diagnose: für Ways kürzer als dies die Rohhöhen aus dem DGM in die GeoParquet-Spalte `rohprofil` schreiben (`[ ]` = nicht verwendet). |

## Methodik

### Höhensampling

Die klassischen Metriken nutzen die Original-Nodes und fügen bei Segmenten über `--resample-m` Zwischenpunkte ein. Gesampelt wird bilinear zwischen den vier umliegenden **Pixelmittelpunkten** (bis zu dieser Version lag die Interpolation beim GeoTIFF um einen halben Pixel versetzt).

### Klassische Metriken

`gradient_abs_avg_pct` mittelt `|dh|/dl` über alle Segmente und erbt damit das DEM-Rauschen: bei σ ≈ 1 m und 25 m Abstand entstehen auf ebener Straße schnell 4–5 %. `gradient_smooth_pct` glättet vorher mit Savitzky-Golay, `gradient_endpoint_pct` vergleicht nur Anfang und Ende. Zwei Schwächen der SG-Variante haben zur Whittaker-Variante geführt:

1. Das Fenster zählt Samples, und die hängen an den OSM-Knoten. In einem synthetischen Test (flaches 20-m-DEM, 0,5 m Rauschen) lag der Rauschboden desselben 500-m-Ways mit 2 Knoten bei 0,66 %, mit einem Knoten alle 4 m bei 2,03 %.
2. Ways mit weniger Samples als das Fenster (kurz, wenige Knoten) bekommen gar keinen Wert.

### Whittaker-Variante

1. Das Profil wird **gleichmäßig** alle `--wh-spacing-m` Meter abgetastet, unabhängig von der Knotendichte.
2. Ein Whittaker-Glätter (Eilers 2003) löst `min Σ w (y − z)² + λ Σ (Δ²z)²`. λ folgt aus der Glättungslänge in Metern, also glättet jeder Way gleich stark. Bei großem λ geht die Lösung in die Regressionsgerade über – kurze Ways bekommen eine robuste mittlere Steigung.
3. NoData und die ersten/letzten `--wh-bridge-buffer-m` Meter an Brückenanschlüssen bekommen Gewicht 0 und werden überbrückt; es gibt kein künstliches Abflachen an den Enden.
4. Kennzahlen: mittlere \|Steigung\|, Netto-Steigung mit Vorzeichen, steilste 50 m, Auf-/Abstieg mit Hysterese, Rest-Streuung.

Im synthetischen Test oben liegt der Rauschboden bei 0,62 % – mit 2 Knoten wie mit Knoten alle 4 m – und auch 70-m-Ways bekommen einen Wert.

### Kurze Ways: Netzkontext

Bei kurzen Ways hat jeder Höhenfehler einen großen Hebel: 30 cm auf 15 m sind schon 2 %. Typische Ursachen sind Brückenenden, die in OSM ein paar Meter neben dem Widerlager liegen, und Geometrie, die neben der Fahrbahn auf Böschung oder Bordstein liegt.

Deshalb sammelt der Hauptdurchlauf für jede Kreuzung (Knoten mit ≥ 2 Ways) eine Höhenschätzung aus allen anliegenden Ways, gewichtet mit der Zahl gültiger Samples im Umkreis von `--wh-anchor-radius-m`. Ways kürzer als `--wh-anchor-max-len-m` werden danach neu geglättet, mit den Höhen der *anderen* Ways an ihren Kreuzungen als zusätzliche Beobachtungen. Echte Rampen bleiben erhalten, weil die Nachbarn den Höhenunterschied mittragen; lokale Ausreißer im eigenen Profil verlieren an Gewicht. Im synthetischen Test (20-m-Link über einer 1,5-m-Senke zwischen ebenen Nachbarn) sinkt die Scheinsteigung von 4,5 % auf 1,4 %, eine echte 4-m-Rampe über 56 m (wahr 7,2 %) liegt bei 7,4 % statt 8,8 %.

Der Brückenpuffer greift außerdem nach Abstand: Endet ein Way 6 m vor einem Brückenende, ohne daran zu hängen, werden seine letzten 15 − 6 = 9 m ignoriert.

Kurze Zufahrten (unter `--wh-approach-max-len-m`, mit `layer` > 0 unter `--wh-approach-layer-max-len-m`), die an einer Brücke oder einem Tunnel enden, behandelt die Pipeline wie das Bauwerk selbst: Ihre Knoten werden zusammen mit der Brücke zwischen verlässlichen Kreuzungen interpoliert. Das fängt den häufigsten Fall im Berliner Benchmark ab, nämlich Brückenenden, die in OSM ein paar Meter neben dem Widerlager liegen. Weil ein Bauwerk das DEM immer Richtung „steiler“ verfälscht (Senke unter der Brücke), zählt die Interpolation bei Zufahrten nur, wenn sie flacher ausfällt als das eigene Profil und unter `--wh-structure-max-grade-pct` bleibt.

### Unterführungen

Unter einer Brücke hat das DGM keine Bodenpunkte und interpoliert zwischen dem, was ringsum liegt, an Bahndämmen auch zwischen den Dammschultern. Entlang der Straße darunter entsteht ein Buckel, den es nicht gibt. Im Berliner Benchmark standen deshalb kurze Ways unter Eisenbahnbrücken ganz oben unter den steilsten Kandidaten.

Erkannt wird eine Unterführung daran, dass eine Brücke (`bridge=*` an Bahn, Straße, Weg, Kanal …) die Straße kreuzt, ohne einen Knoten mit ihr zu teilen. Nicht gezählt werden Straßen mit höherem `layer` als die Brücke und Brücken, die nur mit einem freien Ende auf der Straße liegen. Das Stück unter dem Deck bekommt Gewicht 0, dazu `--unterfuehrung-puffer-m` davor und dahinter; die Glättung überbrückt die Lücke aus den Höhen davor und dahinter. Die Breite des Decks kommt aus einer `man_made=bridge`-Fläche, wenn es eine gibt, sonst aus einer typischen halben Breite (Bahn 7 m, Straße 8 m, Weg 2,5 m) geteilt durch den Sinus des Kreuzungswinkels. Ways, die im Fußabdruck enden (OSM teilt Straßen oft genau an der Brücke), werden dort ebenfalls maskiert. Liegt ein Way zur Hälfte oder mehr unter dem Deck, wird er wie eine Brücke zwischen seinen Nachbarn interpoliert; hängt er nur auf einer Seite an einer bekannten Höhe (etwa eine Sackgasse unter einem Viadukt), bleibt er flach.

Echte Senken (tiefergelegte Durchfahrten) bleiben dabei erhalten, soweit ihre Rampen vor und hinter der Brücke liegen; nur der Boden der Senke unter dem Deck fehlt. Im synthetischen Testgebiet sinkt der Fehler (p95) auf Ways bis 30 m vor und hinter Bahnbrücken von 3,4 auf 1,9 Prozentpunkte (z14). In Berlin betrifft die Erkennung 2.775 Ways (501 unter Bahnbrücken); die Zahl kurzer Ways mit ≥ 6 % sinkt von 95 auf 78, und unter den 15 steilsten steht keine Unterführung mehr (vorher 8). Die Rohprofile zeigen dort Buckel von 3 bis 8 m im DGM.

Für die Pipeline braucht das PBF neben den Straßen auch die Brücken: `osmium tags-filter … w/highway w/bridge w/man_made=bridge`.

### OSM-Prüfung

Mit `--diagnose-json` schreibt die Pipeline Stellen heraus, an denen OSM und Höhenmodell nicht zusammenpassen. In die Steigungen fließt das nicht ein; es hilft, Fehler zu finden, die sich sonst als Scheinsteigung zeigen:

- **Kreuzungen ohne gemeinsamen Knoten:** Zwei Straßen kreuzen sich, ohne verbunden zu sein, und keine ist Brücke oder Tunnel (nur Klassen aus den Kacheln, ohne Flächen). Auf gleichem `layer` fehlt meist ein Kreuzungsknoten oder ein `bridge`/`tunnel`-Tag, auf verschiedenem `layer` das Bauwerk-Tag – dann rechnet die obere Straße mit dem Gelände der unteren.
- **Höhensprünge an Knoten:** Die geglätteten Profile der Ways, die sich an einem Knoten treffen, enden mindestens 1 m auseinander (nur Ways mit genug Messpunkten am Knoten). Typisch für fehlende Brücken- oder Tunnel-Tags, Rampen, Böschungen und Fehler im DGM.
- **Zu steile Brücken/Tunnel:** Die Interpolation zwischen den Anschlüssen wäre steiler als `--wh-structure-max-grade-pct`; das Bauwerk bleibt ohne Wert. Meist hängt ein Ende in OSM auf der falschen Ebene.

`analysis_export.py` legt die Prüfung zusammen mit den vorausgewählten Wegen (kurz unter 100 m und ab 4 % in einer Kenngröße, oder ≥ 3 pp Abweichung zwischen zwei Kenngrößen; höchstens 20.000) als `<name>.analyse.json` neben die Kacheln. „Steigungen rechnen“ und der Berlin-Benchmark erzeugen sie automatisch.

### Unsicherheit

Nicht jede Steigung ist gleich belastbar. `grade_uncert_pct` schätzt, um wie viele Prozentpunkte der robuste Wert danebenliegen kann, und setzt sich aus zwei Teilen zusammen:

- **Querempfindlichkeit**: Das Profil wird zusätzlich `--uncert-lateral-m` Meter links und rechts parallel versetzt abgetastet und genauso geglättet. Wie stark sich die Kennzahl dabei ändert, sagt, wie sehr der Wert an der genauen Lage der OSM-Geometrie hängt. Groß wird das an Böschungen, Stützmauern, Trögen und Brückenrampen; auf einem gleichmäßigen Hang bleibt es klein, weil sich alle drei Profile nur parallel verschieben. Im synthetischen Test zeigt ein 35-m-Way 2 m neben der Wand eines 6 m tiefen Trogs ein ebenes Profil, aber ± 8 %.
- **Zufall**: Höhenfehler an beiden Enden, √(σ_DGM² + `noise_rms_m`²), verteilt auf die Länge: √2 · σ / Länge. Ein sauberer 20-m-Way kommt damit auf etwa ± 0,8 %, ein 500-m-Way auf weniger als ± 0,1 %.

Beide Teile werden quadratisch addiert. Für kurze Ways, die an den Nachbarhöhen verankert wurden, gilt weiter die Unsicherheit des eigenen Profils: Sie beschreibt, wie unübersichtlich das DGM an dieser Stelle ist. Interpolierte Brücken und Zufahrten haben keinen eigenen Wert.

### Glättungs-Verfahren im Vergleich

Welche Glättung die echten Steigungen am besten trifft, ist offen. `--varianten` rechnet deshalb weitere Verfahren im selben Lauf mit, auf denselben Rohdaten (alle 5 m abgetastet, gleiche Masken an Brücken). Je Verfahren kommen `<name>_gradient_pct`, `_net_pct`, `_max_pct`, `_gain_m` und `_loss_m` dazu; die Hauptspalten bleiben unverändert.

| Name | Verfahren |
| --- | --- |
| `netz15_ohne_trend` (auch `netz10_…`, `netz30_…`) | **Netzglättung:** eine Ausgleichsrechnung über alle Abtastpunkte des ganzen Netzes. An gemeinsamen Knoten teilen sich die Ways einen Punkt, jede Kreuzung hat also genau eine Höhe. Minimiert wird Σ (z_i − z_j)² / Δs über alle Abschnitte plus Σ (m/ℓ²) · (z − r)² über alle Punkte, mit der Glättungslänge ℓ. Brücken, Tunnel und überdeckte Ways haben keine Messwerte und laufen als Gerade zwischen ihren Enden. Wie bei Robust gilt das auch für kurze Brückenzufahrten (unter 40 m, auf `layer` > 0 unter 120 m) und Ways, die mindestens zur Hälfte unter einer Brücke liegen: Ihr DGM-Profil ist vom Bauwerk verfälscht. Gelöst mit CG, für Berlin in Sekunden. |
| `netzk80` (auch `netzk40`) | **Netz mit Krümmung:** dieselbe Rechnung über das ganze Netz, bestraft wird aber die Krümmung statt der Steigung, wie bei Whittaker: Σ 2/(h₁+h₂) · ((z_c − z_b)/h₂ − (z_b − z_a)/h₁)² über Tripel aufeinanderfolgender Punkte plus Σ (m/λ) · (z − r)² mit λ = (L/2π)⁴ für die Grenzwellenlänge L. Tripel gibt es entlang jedes Ways und über Knoten hinweg zwischen Ways, die fast gerade (≥ 150°) weiterlaufen. In Lücken ohne Messwert auf der Straße selbst (etwa wo sie unter einer Brücke durchführt) setzt sich die Steigung fort, statt gerade überbrückt zu werden. Brücken, Tunnel, kurze Zufahrten und Ways unter Brücken samt den maskierten 15 m an Brückenenden laufen dagegen gerade zwischen den letzten Messwerten beiderseits, wie bei der Netzglättung erster Ordnung: Verlängert man dort die Steigung der letzten Messwerte, macht schon geringes Rauschen kurze Brücken steil. |
| `netz15`, `netz30`, `netz15_sigma300` | dieselbe Rechnung gegen einen flächigen Trend T (Gauß, σ 150 bzw. 300 m): geglättet wird nur die Abweichung von T, eine geneigte Ebene bleibt dadurch exakt (V6 aus dem Konzept „Höhen am Link“). Senken unter Brücken stecken allerdings im Trend. |
| `trend25` | nur das flächig geglättete Gelände (σ 25 m), am Weg abgelesen |
| `valhalla` | Rohhöhen alle 60 m, Steigung 0 unter 10 m, wie der Router Valhalla |
| `roh` | Rohhöhen alle 5 m ohne Glättung, als Untergrenze |

Für die Varianten hält der Lauf alle Profile im Speicher und schreibt erst am Schluss; gedacht ist das für Vergleiche an einzelnen Städten, nicht für ganz Deutschland.

Bewertet wird zweimal:
- **`synthetic_benchmark.py`:** eine Kleinstadt mit bekannter Wahrheit: Hügel, Flusstal mit Brücken (Enden in OSM bis 3 m daneben), Trog mit Wänden, Dämme mit echten kurzen Rampen, ein Bahndamm mit Durchfahrten (teils echte Senken, im DGM ein Buckel unter jedem Brückendeck), Gräben, Fehler im DGM, versetzte OSM-Geometrie (σ 1,8 m). Der Bericht zeigt je Verfahren den Fehler gegen die Wahrheit, getrennt nach flachen, steilen und kurzen Ways, Brücken und der Netto-Steigung.
- **Berlin-Benchmark:** `compare_variants.py --rangliste` mit Rauschboden, kurzen steilen Ways, OSM-`incline`, Anstieg je km, steilen Brücken und Stabilität über z13/z14/z15.

### Brücken, Tunnel, überdeckte Strecken

Das DEM zeigt dort das Gelände unter bzw. über dem Bauwerk. Die klassischen Spalten bleiben 0. Für die Whittaker-Spalten werden die Knoten der entkoppelten Ways zwischen den Höhen der Anschluss-Ways interpoliert (harmonische Interpolation je Zusammenhangskomponente, für eine einfache Kette linear entlang der Strecke). GraphHopper und openrouteservice interpolieren Brücken und Tunnel ebenso.

### Verarbeitung

Pass 1 zählt die Ways und sammelt die Endknoten entkoppelter Ways, Pass 2 sammelt die Geometrien. Danach werden die Ways in räumlicher Reihenfolge (Morton-Ordnung der z14-Kachel) berechnet, damit der Kachel-Cache der PMTiles-Quelle trifft, und zum Schluss die Brücken/Tunnel. Die Geometrien liegen dafür im Speicher; für ein großes Bundesland sind das wenige GB.

Das Rechnen pro Way und das Verankern kurzer Ways verteilt `--workers` auf mehrere Prozesse. Jeder bekommt zusammenhängende Stücke der räumlichen Reihenfolge (etwa acht je Prozess) und öffnet die Höhenquelle selbst, dekodiert also nur die Kacheln seiner Stücke. Die Ergebnisse kommen in der ursprünglichen Reihenfolge zurück; Knotenkonsens, Brücken-Interpolation und das Schreiben laufen im Hauptprozess. Das Ergebnis ist bitgleich zum Lauf mit `--workers 1` (Test `tests/test_parallel.py`; im Benchmark per Label `gegenprobe`). Den meisten Speicher braucht der Kachel-Cache: bis zu `--dem-cache-tiles` MiB je Prozess.

## Kacheln für die Viz

`viz/preprocessing/build_pmtiles.sh <input.parquet|.fgb> [name]` ruft manby mit den bisherigen tippecanoe-Optionen auf und schreibt MLT direkt nach `viz/data/<name>.mlt.pmtiles` (Details in `viz/preprocessing/MLT.md`). `upload_pmtiles.sh` synct sie in den B2-Bucket.

In der Viz:
- Metrik **„Robust"** färbt nach `gradient_wh_pct`. Sie ist Standard, sobald neue Kacheln geladen sind (per `data/regions.json` oder `?pmtiles=`); die alten v02-Kacheln haben sie nicht.
- Ways ohne Wert in der gewählten Metrik sind **grau** statt als 0 % eingefärbt.
- Ways mit `grade_uncert_pct` ab 2 Prozentpunkten (`UNCERTAIN_MIN_PCT` in `viz/js/state/appState.js`) sind **gestrichelt** und blasser. In der Legende lassen sie sich auch ausblenden oder normal zeichnen; das Panel zeigt beim Überfahren „± x %“.
- Tragen die Kacheln Glättungs-Varianten (`--varianten`, im Workflow „Steigungen rechnen“ das Feld `varianten`), erscheint unter den Metriken die Auswahl **„Variante zum Vergleich“**. Unter der Auswahl steht zu jeder Metrik und Variante eine kurze Methodik; beim Überfahren listet das Panel die Werte aller Varianten. Die Varianten liest die Viz aus den Feldern im PMTiles-Header.
- Das Live-Profil nutzt Mapterhorn z14 bilinear, also dieselbe Stufe wie die Pipeline, und tastet bis 1,5 km Länge wie die Pipeline alle 5 m ab. Was die Pipeline ohne DGM gerechnet hat (unter Brücken, am Brückenanschluss, interpolierte Zufahrten; Spalte `dem_masked_iv`), ist im Profil grau schraffiert.
- **Analyse** (Akkordeon oben im Panel) zum Aufspüren systematischer Fehler im Kartenausschnitt:
  - *Steilste kurze:* die 15 steilsten kurzen Wege in der Kenngröße, nach der die Karte gefärbt ist (Länge und Schwelle wählbar), dazu die Fehlerbilder der Kandidaten als Filter mit Anzahl: unter Bahnbrücke, unter anderer Brücke, an Brücke/Tunnel, Brücke/Tunnel, unsicher, verankert, ohne Auffälligkeit.
  - *Größte Abweichung:* wo zwei Kenngrößen oder Varianten am weitesten auseinanderliegen.
  - *OSM-Prüfung:* Kreuzungen ohne Knoten, Höhensprünge an Knoten und zu steile Brücken/Tunnel aus der Analyse-Datei (siehe OSM-Prüfung), mit Link zur Stelle auf openstreetmap.org.
  - Bereich: *Kartenausschnitt* (die geladenen Kacheln) oder *ganze Region*, wenn neben den Kacheln eine `<name>.analyse.json` liegt; dann gelten deren Vorauswahl-Grenzen, die Liste weist darauf hin.
  - Ein Klick zoomt hin und pinnt den Weg samt Profil; die Leiste unter dem Kopf geht mit ‹ › durch die Liste. Im Ausschnitt folgt die Liste der Karte, bis ein Eintrag angeklickt wird, und bleibt dann stehen; ↻ holt den aktuellen Ausschnitt. Unter Zoom 13 fehlen kleinere Straßen in den Kacheln, die Liste sagt das dazu.
- `?pmtiles=<url>` (auch mehrere, kommagetrennt) zeigt beliebige Archive an, z. B. ein frisch gebautes Tileset aus dem Bucket.
- `?datensatz=<id>` wählt einen Datensatz der veröffentlichten Seite (`data/datasets.json`), z. B. `?datensatz=stuttgart_benchmark`. Dieselbe Auswahl steht im Kartenmenü unter „Datensatz“. Ohne Position in der URL springt die Karte auf die Ausdehnung des Datensatzes.

## GitHub Actions

| Workflow | Zweck |
| --- | --- |
| `tests.yml` | Unit- und End-to-end-Tests mit synthetischen Daten (inkl. manby-Build), bei jedem Push/PR. |
| `gradients.yml` | Pro Region OSM-Extrakt → Mapterhorn-Ausschnitt → Steigungen → GeoParquet; dann zusammenführen, Grenz-Duplikate entfernen, MLT-PMTiles bauen, optional nach B2. Manuell (Regionen, Zoom, Name) oder monatlich für alle Länder. |
| `benchmark.yml` | Eine Stadt mit allen Glättungs-Verfahren auf z13/z14/z15 (Städte in `pipeline/benchmark_staedte.json`: Berlin flach, Stuttgart hügelig), Rangliste, synthetisches Testgebiet, Ausreißer und OSM-Prüfung als Job-Summary und PR-Kommentar. Manuell (Stadt wählen) oder per Label am PR: `benchmark` für Berlin, `benchmark-stuttgart` für Stuttgart. |
| `pages.yml` | „Karte veröffentlichen“: Viz aus `main` plus Kacheln auf GitHub Pages. Hauptdatensatz aus „Steigungen rechnen“ (mit `pages`), dazu je Stadt die Kacheln des jüngsten erfolgreichen Benchmarks mit allen Glättungs-Varianten (`pipeline/pages_collect.py`). Was online ist und kein neueres Artefakt hat, bleibt stehen. Läuft nach jedem Benchmark, wenn sich die Viz auf `main` ändert, und von Hand. |
| `osm-cache.yml` | Hält den Berlin-Extrakt im Cache von `main` aktuell (montags, oder von Hand), damit PR-Benchmarks nicht von Geofabrik abhängen. |
| `mirror-mapterhorn.yml` | Spiegelt einen Mapterhorn-Ausschnitt (Default Deutschland, z13–14) in den B2-Bucket. Erst mit `dry_run` die Größen ansehen. |

**OSM-Vorrat:** Der gefilterte Extrakt je Region (Straßen und alle Brücken) bleibt im Actions-Cache (`.github/actions/osm-extrakt`, `pipeline/osm_extract.sh`). Neu von Geofabrik geladen wird erst, wenn er älter als 7 Tage ist (Variable `OSM_MAX_TAGE`), wenn es keinen gibt, oder mit dem Schalter `osm_frisch` – etwa nach eigenen Korrekturen in OSM. Ist Geofabrik nicht erreichbar, bleibt es beim älteren Vorrat (mit Warnung). Der OSM-Stand steht in der Run-Übersicht. GitHub löscht Caches, die 7 Tage nicht benutzt wurden; der Vorrat einer Region lebt also eine Woche über ihren letzten Lauf hinaus.

Einstellungen unter Settings → Secrets and variables → Actions:

- Secrets `B2_APPLICATION_KEY_ID`, `B2_APPLICATION_KEY` (nur für Upload/Mirror)
- Variable `B2_BUCKET_NAME` (Default `gradients2osm`)
- Variable `DEM_BASE`, sobald der Mirror steht, z. B. `https://tiles.vizsim.de/file/gradients2osm/mapterhorn/`
- Variable `SONNY_DTM_URL` (optional, für den Benchmark-Vergleich)
- Variable `OSM_MAX_TAGE` (optional, Default 7): so alt darf der OSM-Vorrat werden, bevor neu geladen wird

Die Runner für öffentliche Repos haben 4 vCPU, 16 GB RAM und 14 GB SSD bei max. 6 h pro Job. Jede Region läuft in einem eigenen Job und zieht nur ihren DEM-Ausschnitt; Zwischenergebnisse wandern als Artefakte (3 Tage) zum Tiles-Job.

## Deploy der Viz

- **Ohne B2 (kleine Regionen, z. B. Berlin):** Settings → Pages → Source „GitHub Actions“. Dann „Steigungen rechnen“ mit `pages` starten: die Viz wird mitsamt Tileset und einer `data/regions.json` veröffentlicht, unter https://vizsim-lab.github.io/gradients2osm/
- **Mit B2 (ganz Deutschland):** `publish` lädt das Tileset in den Bucket, die Viz holt es über `tiles.vizsim.de`. Die CORS-Regeln des Buckets müssen die Domain der Viz erlauben.
- **Neues Tileset ansehen:** `…/viz/?pmtiles=<name>.mlt.pmtiles` (ohne Schema wird erst `viz/data/`, dann der Bucket gefragt).
- **Dauerhaft umstellen:** `DEFAULT_GRADIENT_REGIONS` in `viz/js/map/initMap.js`.

## Werkzeuge im Repo

- `analyze_gradients.py` – Plausibilitäts-Check einer CSV (Verteilungen, Rauschboden, Beispiele).
- `compare_variants.py` – Vergleich mehrerer Runs, Markdown-Ausgabe; `--rangliste` mit einer Zeile je Glättungs-Verfahren (`PFAD#VARIANTE`).
- `find_outliers.py` – kurze, steile Ways mit OSM-Links, auch mit Werten anderer Verfahren als Spalten.
- `synthetic_benchmark.py` – synthetisches Testgebiet mit bekannter Wahrheit für den Vergleich der Glättungs-Verfahren.
- `network_smoothing.py` – die Glättungs-Varianten (Netzglättung erster Ordnung und mit Krümmung, Trend, Valhalla-artig, roh).
- `osm_checks.py` – OSM-Prüfung (Kreuzungen ohne Knoten, Höhensprünge an Knoten), genutzt von `way_gradients.py --diagnose-json`.
- `analysis_export.py` – Analyse-Datei `<name>.analyse.json` neben den Kacheln: vorausgewählte Wege der ganzen Region und die OSM-Prüfung für den Analyse-Modus der Viz; `--markdown` für den Bericht.
- `pipeline/` – Helfer für die Workflows (Regionsliste, Mapterhorn-Archive, Zusammenführen).
- `uv run pytest` – Tests; `tests/synthetic.py` erzeugt Terrarium-PMTiles und ein PBF mit Brücke.
- `node --test viz/tests/*.test.mjs` – Tests der reinen JS-Logik der Viz (Analyse), ohne Browser und ohne Pakete.

## Lizenz / Hinweise

OSM-Daten unter ODbL. Höhendaten-Lizenz je nach Quelle: Mapterhorn listet alle Quellen unter [mapterhorn.com/attribution](https://mapterhorn.com/attribution) (für Deutschland u. a. dl-de/by-2-0, dl-de/zero-2-0, CC BY 4.0); Sonny-DTMs stehen unter CC BY 4.0.
