# Glättungs-Verfahren im Vergleich

[← README](../README.md) · Hauptverfahren im Detail: [methodik.md](methodik.md)

Welche Glättung echte Steigungen am besten trifft, prüft `--varianten`: Es rechnet weitere Verfahren im selben Lauf mit, auf denselben Rohdaten (alle 5 m abgetastet, gleiche Masken an Brücken und unter Brücken). Je Verfahren kommen `<name>_gradient_pct`, `_net_pct`, `_max_pct`, `_gain_m` und `_loss_m` dazu; die Hauptspalten bleiben unverändert. In der Karte stehen die Varianten unter „Karte färben nach“ in der Gruppe „Varianten zum Vergleich“.

## Verfahren

| Name | Verfahren |
| --- | --- |
| Robust (Hauptspalten `*_wh_*`) | Whittaker je Way, 80 m, mit Netzkontext und Interpolation der Bauwerke, siehe [Methodik](methodik.md). |
| `netzk80` (auch `netzk60`, `netzk40`) | **Netz mit Krümmung:** eine Ausgleichsrechnung über alle Abtastpunkte des ganzen Netzes, jede Kreuzung hat genau eine Höhe. Bestraft wird die Krümmung wie bei Whittaker: Σ 2/(h₁+h₂) · ((z_c − z_b)/h₂ − (z_b − z_a)/h₁)² über Tripel aufeinanderfolgender Punkte plus Σ (m/λ) · (z − r)² mit λ = (L/2π)⁴ für die Grenzwellenlänge L. Tripel gibt es entlang jedes Ways und über Knoten hinweg zwischen Ways, die fast gerade (≥ 150°) weiterlaufen. In Lücken auf der Straße selbst (wo sie unter einer Brücke durchführt) setzt sich die Steigung fort. |
| `netz15_ohne_trend` (auch `netz10_…`, `netz30_…`) | **Netzglättung erster Ordnung:** dieselbe Netzrechnung, bestraft wird die Steigung: Σ (z_i − z_j)² / Δs plus Σ (m/ℓ²) · (z − r)² mit der Glättungslänge ℓ. Sehr ruhig, flacht aber echte kurze Rampen ab. |
| `netz15`, `netz30`, `netz15_sigma300` | Netzglättung gegen einen flächigen Trend T (Gauß, σ 150 bzw. 300 m): Geglättet wird nur die Abweichung von T, eine geneigte Ebene bleibt exakt. Senken unter Brücken stecken allerdings im Trend. |
| `trend25` | nur das flächig geglättete Gelände (σ 25 m), am Weg abgelesen |
| `valhalla` | **Der Router Valhalla nachgebaut** (Stand Dezember 2026), ohne unsere Masken und Plausibilitätsregeln: je Kante zwischen Kreuzungen Höhen alle 60 m ab dem Anfang plus das Ende, jede Abschnittssteigung durch 60 m geteilt (auch Reststücke und Kanten unter 60 m), energiegewichtet gemittelt (1 + g/7 bergauf, 1 + g/17 bergab) und auf Valhallas 4-bit-Klassen (rund 1,7 %) gerundet; unter 10 m 0. Brücken und Tunnel aus dem DGM an den Enden, auf ±3 % gekappt. |
| `grob60` | Rohhöhen gleichmäßig alle höchstens 60 m je Way, echte Länge, Steigung 0 unter 10 m. Hieß bis Dezember 2026 `valhalla`, bildete Valhalla aber nicht ab. |
| `roh` | Rohhöhen alle 5 m ohne Glättung, als Untergrenze |
| Endpunkt (`#endpunkt`, keine eigene Variante) | Die klassische Spalte `gradient_endpoint_pct` mit Vorzeichen (`grade_endpoint_net_pct`): Höhen nur an den Enden des Ways, so wie MATSim heute die Steigung aus den Höhen der Linkknoten rechnet. Bauwerke 0, Höhen an Bauwerksanschlüssen verworfen, unter 15 m kein Wert. |

**Bauwerke in allen Netz-Varianten:** Brücken, Tunnel, überdeckte Ways, kurze Brückenzufahrten (unter 40 m, auf `layer` > 0 unter 120 m), Ways, die mindestens zur Hälfte unter einer Brücke liegen, und kurze Ways, die für ihre Straßenklasse zu steil oder an einer Brücke sehr unsicher sind, zählen nur mit ihren Knoten, wie bei Robust. Bleibt ein Way dann über der Grenze seiner Straßenklasse, bekommt er auch hier keinen Wert. Bei Netz mit Krümmung bilden sie zusammen mit den maskierten 15 m an Brückenenden eine Lücke ohne Krümmungsterm, die gerade zwischen den letzten Messwerten beiderseits gefüllt wird. Verlängerte man dort die Steigung der letzten Messwerte, machte schon geringes Rauschen kurze Brücken steil.

Gelöst wird mit CG (Jacobi-Vorkonditionierung, Startwert aus der Netzglättung erster Ordnung). Netz mit Krümmung braucht in einem Stück für Stuttgart rund 17 s je Zoomstufe, für Berlin (2,4 Mio. Punkte) rund 3 Minuten.

**Kacheln:** Seit #22 rechnet die Pipeline die Netz-Varianten in Kacheln von 10 km mit 500 m Überlappung (`--network-tile-km`, `--network-overlap-m`), verteilt auf die Prozesse. Jede Kachel nimmt alle Ways auf, die in sie samt Überlappung hineinreichen, dazu alles, was über Brücken und Tunnel daran hängt; zählen tun nur die Ways, deren Mitte in der Kachel liegt. Weil die Glättung nur einige zehn Meter weit reicht, weichen die Kacheln im Test um weniger als 0,001 Prozentpunkte von der Rechnung in einem Stück ab. So bleibt der Speicher je Kachel klein, auch für große Bundesländer. `--network-tile-check` rechnet zum Vergleich zusätzlich in einem Stück; der Benchmark tut das auf z14.

## Wie bewertet wird

- **Testgebiet mit bekannter Wahrheit** (`synthetic_benchmark.py`): eine Kleinstadt mit Hügeln, Flusstal mit Brücken (Enden in OSM bis 3 m daneben), Trog mit Wänden, Dämmen mit echten kurzen Rampen, Bahndamm mit Durchfahrten (jede zweite 1,5 m abgesenkt, im DGM ein Buckel unter jedem Deck), Gräben, DGM-Fehlern und versetzter OSM-Geometrie (σ 1,8 m). Gemessen wird der Fehler gegen die Wahrheit, getrennt nach flachen, steilen und kurzen Ways, Brücken und der Netto-Steigung, dazu der Längenanteil mit richtiger HBEFA-Klasse (0, ±2, ±4, ±6 %, Grenzen bei 1, 3 und 5 %), weil Emissionsmodelle damit rechnen.
- **Echte Städte** (Workflow „Benchmark“, `compare_variants.py --rangliste`): Berlin (flach) und Stuttgart (hügelig, 210–550 m) ohne Wahrheit, aber mit Rauschboden auf sicher flachen Ways, kurzen steilen Ways, Abgleich mit OSM-`incline`-Tags, Anstieg je km, steilen Bauwerken und Stabilität über z13/z14/z15.

## Stand (13.12.2026, z14)

| | Robust | Netz mit Krümmung 80 m | 60 m | 40 m | Netz ℓ 15 m ohne Trend |
| --- | --- | --- | --- | --- | --- |
| Testgebiet: Fehler p95 | 0,98 pp | **0,47 pp** | 0,62 | 0,91 | 0,57 |
| Testgebiet: Netto-Steigung p95 | 1,00 pp | **0,49 pp** | 0,58 | 0,76 | 0,50 |
| Testgebiet: an Bahnbrücken p95 | **1,9 pp** | 3,9 pp | 3,0 | 2,0 | 4,5 |
| `incline` Berlin / Stuttgart (Median pp) | 0,35 / 1,50 | **0,29 / 1,49** | 0,28 / 1,50 | 0,28 / 1,53 | 0,27 / 1,62 |
| Kurze Ways ≥ 6 %, Berlin / Stuttgart | 77 / 784 | 50 / 739 | 57 / 742 | 63 / 745 | 28 / 549 |
| Anstieg m/km, Berlin / Stuttgart | 2,22 / 13,06 | 2,15 / 12,90 | 2,17 / 12,93 | 2,19 / 12,96 | 1,99 / 12,19 |
| Stabilität gegen z13, Berlin / Stuttgart | 0,13 / 0,12 | **0,07 / 0,07** | – | – | 0,06 / 0,05 |
| Bauwerke > 6 %, Berlin / Stuttgart | 2 / 7 | 5 / 5 | 5 / 6 | 5 / 6 | 1 / 3 |

- **Netz mit Krümmung 80 m** ist der Favorit fürs Hauptverfahren: halber Fehler gegenüber Robust im Testgebiet, gleich gut oder besser bei `incline`, halb so viel Schwankung zwischen den Zoomstufen, weniger kurze Scheinsteigungen. Echte Steigung bleibt erhalten: In Stuttgart gehen gut 1 % des Anstiegs verloren, bei Netz ℓ 15 m 7 %.
- **Schwäche:** Echte kurze Senken an Unterführungen werden flacher, weil 80 m über das ganze Netz auch eine 60 m breite Senke glätten. Robust glättet je Way, auf einem 17-m-Way bleibt eine gerade Rampe erhalten. 60 m hilft dort nur halb und ist überall sonst schlechter.
- **Trend** bringt weder im flachen Berlin noch in Stuttgart etwas.
- **Brücken bei Netz mit Krümmung** (#13, #15, #17): Krümmung über Brückenenden setzte die Rampe in die Brücke fort; ohne Kopplung verlängerte jede Zufahrt ihre verrauschte Endsteigung (in der Simulation 54 % der 8-m-Brücken mehr als 6 pp daneben). Erst die gerade gefüllte Lücke samt Robusts Regeln für Zufahrten brachte die Bauwerke auf das Niveau von Robust.

Die vollständigen Berichte stehen als Kommentar an den PRs mit Label `benchmark`/`benchmark-stuttgart`. Das Log von „Varianten rechnen“ listet je Variante die Bauwerke über 6 % mit Way-ID.
