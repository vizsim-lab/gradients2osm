# Methodik

[← README](../README.md) · Vergleich der Glättungs-Verfahren: [glaettung.md](glaettung.md)

Diese Seite beschreibt das Hauptverfahren **Robust** (Spalten `*_wh_*`) und alles, was drumherum passiert: Masken an Brücken, Unterführungen, Unsicherheit, OSM-Prüfung.

## Höhensampling

- **Robust** und die Netz-Varianten tasten jeden Way **gleichmäßig** alle `--wh-spacing-m` Meter (Default 5) ab, unabhängig davon, wie dicht er gemappt ist.
- Die **klassischen Metriken** nutzen die OSM-Knoten und fügen bei Segmenten über `--resample-m` (25 m) Zwischenpunkte ein.

Gesampelt wird bilinear zwischen den vier umliegenden Pixelmittelpunkten.

## Klassische Metriken

`gradient_abs_avg_pct` mittelt \|dh\|/dl über alle Segmente und erbt damit das DGM-Rauschen: Bei σ ≈ 1 m und 25 m Abstand entstehen auf ebener Straße schnell 4–5 %. `gradient_smooth_pct` glättet vorher mit Savitzky-Golay, `gradient_endpoint_pct` vergleicht nur Anfang und Ende.

Zwei Schwächen der Savitzky-Golay-Variante haben zu Robust geführt:

1. Das Fenster zählt Samples, und die hängen an den OSM-Knoten. In einem synthetischen Test (flaches DGM, 0,5 m Rauschen) lag der Rauschboden desselben 500-m-Ways mit 2 Knoten bei 0,66 %, mit einem Knoten alle 4 m bei 2,03 %.
2. Ways mit weniger Samples als das Fenster bekommen gar keinen Wert.

## Robust: Whittaker je Way

1. Gleichmäßig alle 5 m abtasten.
2. Ein Whittaker-Glätter (Eilers 2003) löst `min Σ w (y − z)² + λ Σ (Δ²z)²`. λ folgt aus der Glättungslänge in Metern (`--wh-cutoff-m`, 80 m), also glättet jeder Way gleich stark. Bei großem λ geht die Lösung in die Regressionsgerade über: Kurze Ways bekommen eine robuste mittlere Steigung.
3. NoData und die ersten bzw. letzten `--wh-bridge-buffer-m` Meter an Brückenanschlüssen bekommen Gewicht 0 und werden überbrückt, ohne künstliches Abflachen an den Enden. Der Puffer greift auch nach Abstand: Endet ein Way 6 m vor einem Brückenende, ohne daran zu hängen, fallen seine letzten 15 − 6 = 9 m weg.
4. Kennzahlen: mittlere \|Steigung\|, Netto-Steigung mit Vorzeichen, steilste 50 m, Auf- und Abstieg mit Hysterese, Reststreuung.

Im synthetischen Test oben liegt der Rauschboden bei 0,62 %, mit 2 Knoten wie mit Knoten alle 4 m, und auch 70-m-Ways bekommen einen Wert.

## Kurze Ways: Netzkontext

Bei kurzen Ways hat jeder Höhenfehler einen großen Hebel: 30 cm auf 15 m sind schon 2 %. Typische Ursachen sind Brückenenden, die in OSM ein paar Meter neben dem Widerlager liegen, und Geometrie auf Böschung oder Bordstein.

Deshalb sammelt der Hauptdurchlauf für jede Kreuzung (Knoten mit ≥ 2 Ways) eine Höhenschätzung aus allen anliegenden Ways, gewichtet mit der Zahl gültiger Samples im Umkreis von `--wh-anchor-radius-m`. Ways kürzer als `--wh-anchor-max-len-m` werden danach neu geglättet, mit den Höhen der *anderen* Ways an ihren Kreuzungen als zusätzliche Beobachtungen. Echte Rampen bleiben erhalten, weil die Nachbarn den Höhenunterschied mittragen; lokale Ausreißer verlieren an Gewicht.

Im synthetischen Test (20-m-Link über einer 1,5-m-Senke zwischen ebenen Nachbarn) sinkt die Scheinsteigung von 4,5 % auf 1,4 %. Eine echte 4-m-Rampe über 56 m (wahr 7,2 %) liegt bei 7,4 % statt 8,8 %.

## Brücken, Tunnel, Zufahrten

Das DGM zeigt dort das Gelände unter bzw. über dem Bauwerk. Die klassischen Spalten bleiben 0. Für die robusten Spalten werden die Knoten der Bauwerke zwischen den Höhen der Anschluss-Ways interpoliert (harmonisch je Zusammenhangskomponente, für eine einfache Kette linear entlang der Strecke). GraphHopper und openrouteservice machen es ebenso.

**Kurze Zufahrten** (unter `--wh-approach-max-len-m`, mit `layer` > 0 unter `--wh-approach-layer-max-len-m`), die an einem Bauwerk enden, behandelt die Pipeline wie das Bauwerk selbst. Das fängt den häufigsten Fall im Berliner Benchmark ab: Brückenenden, die in OSM ein paar Meter neben dem Widerlager liegen. Weil ein Bauwerk das DGM immer Richtung „steiler“ verfälscht (Senke unter der Brücke), zählt die Interpolation bei Zufahrten nur, wenn sie flacher ausfällt als das eigene Profil und unter `--wh-structure-max-grade-pct` bleibt.

## Zu steil für die Straßenklasse

Kurze Ways (unter `--wh-class-check-max-len-m`, 100 m) dürfen nicht steiler sein, als ihre Straßenklasse hergibt (`--wh-class-max-grade`): motorway und trunk 8 %, primary und secondary 12 %, tertiary 18 %, Rampen (`_link`) wie ihre Klasse, alle anderen ohne Grenze. Liegt das eigene Profil darüber, zeigt das DGM fast immer etwas anderes als die Straße: eine Stützmauer oder Trogwand neben der Linie, den Einschnitt unter einer Brücke, der über die maskierten Meter hinausreicht, oder eine Brücke ohne `bridge`-Tag.

- Solche Ways laufen wie Brückenzufahrten gerade zwischen ihren Nachbarn, wenn das unter der Grenze bleibt.
- Liegen die Nachbarn selbst so weit auseinander (etwa eine Rampe zwischen zwei Ebenen eines Knotens), bekommt der Way **keinen Wert** und steht in der OSM-Prüfung.
- Ebenso laufen kurze Ways an einer Brücke gerade zwischen ihren Nachbarn, wenn ihre Unsicherheit mindestens `--wh-bridge-uncert-max-pct` (2,5 %) beträgt, sofern das flacher ist.
- Lange Ways behalten ihr Profil: Über die Länge ist der Wert aus dem DGM belastbar, und echte steile Straßen sollen nicht verschwinden.

Beispiele aus den Benchmarks: Frankfurter Allee an der Ringbahn (Berlin, primary, 44 m, 12,6 %, der Einschnitt reicht über die Maske hinaus) und eine 21-m-Rampe an der B 10/B 14 bei der Leuze (Stuttgart, primary_link, 40,5 %, 8-m-Stufe im DGM). Dieselben Regeln gelten für die Netz-Varianten.

## Unterführungen

Unter einer Brücke hat das DGM keine Bodenpunkte und interpoliert zwischen dem, was ringsum liegt, an Bahndämmen auch zwischen den Dammschultern. Entlang der Straße darunter entsteht ein Buckel, den es nicht gibt.

- **Erkennung:** Eine Brücke (`bridge=*` an Bahn, Straße, Weg, Kanal …) kreuzt die Straße, ohne einen Knoten mit ihr zu teilen. Nicht gezählt werden Straßen mit höherem `layer` als die Brücke und Brücken, die nur mit einem freien Ende auf der Straße liegen.
- **Maske:** Das Stück unter dem Deck bekommt Gewicht 0, dazu `--unterfuehrung-puffer-m` davor und dahinter; die Glättung überbrückt die Lücke. Die Breite des Decks kommt aus einer `man_made=bridge`-Fläche, sonst aus einer typischen halben Breite (Bahn 7 m, Straße 8 m, Weg 2,5 m) geteilt durch den Sinus des Kreuzungswinkels.
- **Kurze Stücke:** Ways, die im Fußabdruck enden, werden dort ebenfalls maskiert. Liegt ein Way zur Hälfte oder mehr unter dem Deck, wird er wie eine Brücke zwischen seinen Nachbarn interpoliert; hängt er nur auf einer Seite an einer bekannten Höhe, bleibt er flach.

Echte Senken (tiefergelegte Durchfahrten) bleiben erhalten, soweit ihre Rampen vor und hinter der Brücke liegen. Im synthetischen Testgebiet sinkt der Fehler (p95) auf Ways bis 30 m an Bahnbrücken von 3,4 auf 1,9 Prozentpunkte (z14). In Berlin betrifft die Erkennung 2.775 Ways (501 unter Bahnbrücken); die Zahl kurzer Ways mit ≥ 6 % sinkt von 95 auf 78, und unter den 15 steilsten steht keine Unterführung mehr (vorher 8).

Das PBF braucht dafür neben den Straßen auch die Brücken: `osmium tags-filter … w/highway w/bridge w/man_made=bridge`.

## Unsicherheit

`grade_uncert_pct` schätzt, um wie viele Prozentpunkte die robuste Steigung danebenliegen kann. Zwei Teile, quadratisch addiert:

- **Querempfindlichkeit:** Das Profil wird zusätzlich `--uncert-lateral-m` Meter links und rechts versetzt abgetastet und genauso geglättet. Groß wird das an Böschungen, Stützmauern, Trögen und Brückenrampen; auf einem gleichmäßigen Hang bleibt es klein. Im synthetischen Test zeigt ein 35-m-Way 2 m neben der Wand eines 6 m tiefen Trogs ein ebenes Profil, aber ± 8 %.
- **Zufall:** Höhenfehler an beiden Enden, √(σ_DGM² + `noise_rms_m`²), verteilt auf die Länge: √2 · σ / Länge. Ein sauberer 20-m-Way kommt so auf etwa ± 0,8 %, ein 500-m-Way auf unter ± 0,1 %.

Verankerte kurze Ways behalten die Unsicherheit ihres eigenen Profils. Interpolierte Brücken und Zufahrten haben keine. Ways mit ± ≥ 2 % haben im Testgebiet einen Fehler-p95 von 3,5 pp, die übrigen 0,7 pp.

## OSM-Prüfung

Mit `--diagnose-json` schreibt die Pipeline Stellen heraus, an denen OSM und Höhenmodell nicht zusammenpassen. In die Steigungen fließt das nicht ein.

- **Kreuzungen ohne gemeinsamen Knoten:** Zwei Straßen kreuzen sich ohne Verbindung, und keine ist Brücke oder Tunnel. Auf gleichem `layer` fehlt meist ein Knoten oder ein `bridge`/`tunnel`-Tag, auf verschiedenem `layer` das Bauwerk-Tag.
- **Höhensprünge an Knoten:** Die geglätteten Profile der Ways an einem Knoten enden mindestens 1 m auseinander. Typisch für fehlende Bauwerk-Tags, Rampen, Böschungen und DGM-Fehler.
- **Zu steile Brücken/Tunnel:** Die Interpolation wäre steiler als `--wh-structure-max-grade-pct`; das Bauwerk bleibt ohne Wert. Meist hängt ein Ende in OSM auf der falschen Ebene.
- **Zu steil für die Straßenklasse:** kurze Ways, die auch zwischen ihren Nachbarn über der Grenze ihrer Klasse lägen und deshalb keinen Wert haben (siehe oben).

`analysis_export.py` legt die Prüfung zusammen mit vorausgewählten Wegen (kurz unter 100 m und ab 4 % in einer Kenngröße, oder ≥ 3 pp Abweichung zwischen zwei Kenngrößen; höchstens 20.000) als `<name>.analyse.json` neben die Kacheln. Die Workflows erzeugen sie automatisch; die Karte zeigt sie im Analyse-Modus.

## Verarbeitung

- Pass 1 zählt die Ways und sammelt die Endknoten der Bauwerke, Pass 2 die Geometrien. Gerechnet wird in räumlicher Reihenfolge (Morton-Ordnung der z14-Kachel), damit der Kachel-Cache trifft, zum Schluss die Bauwerke. Die Geometrien liegen dafür im Speicher; für ein großes Bundesland sind das wenige GB.
- `--workers` verteilt das Rechnen je Way und das Verankern auf mehrere Prozesse. Jeder bekommt zusammenhängende Stücke der räumlichen Reihenfolge und öffnet die Höhenquelle selbst. Knotenkonsens, Bauwerks-Interpolation und das Schreiben laufen im Hauptprozess.
- Das Ergebnis ist bitgleich zum Lauf mit `--workers 1` (`tests/test_parallel.py`, im Benchmark per Label `gegenprobe`). Den meisten Speicher braucht der Kachel-Cache: bis zu `--dem-cache-tiles` MiB je Prozess.
- Mit `--varianten` hält der Lauf alle Profile im Speicher und schreibt erst am Schluss; das ist für Städte gedacht, nicht für ganz Deutschland.
