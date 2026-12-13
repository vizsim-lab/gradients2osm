// Glättungs-Varianten aus way_gradients.py --varianten (network_smoothing.py).
// Die Kacheln tragen je Variante eine Spalte <name>_gradient_pct; hier stehen
// Beschriftung und Methodik-Text dazu, abgeleitet aus dem Namen wie in Python
// (parse_variant): netz15, netz30_ohne_trend, netz15_sigma300, netzk80, trend25, valhalla, roh.

const VARIANT_COLUMN = /^((?:netzk?|trend)\d[\w.]*|valhalla|roh)_gradient_pct$/;

const fmt = (value) => String(Number(value)).replace('.', ',');

export function variantFromColumn(column) {
  const m = VARIANT_COLUMN.exec(column);
  return m ? m[1] : null;
}

export function describeVariant(name) {
  let m = /^netzk(\d+(?:\.\d+)?)$/.exec(name);
  if (m) {
    const cutoff = fmt(m[1]);
    return {
      label: `Netz mit Krümmung ${cutoff} m`,
      rank: 5 + Number(m[1]) / 1000,
      info: `Netzglättung über alle Messpunkte des ganzen Netzes wie „Netz“, jede Kreuzung hat genau eine Höhe. `
        + `Ausgeglichen wird aber die Krümmung (wie bei „Robust“, Wellen unter etwa ${cutoff} m), nicht die Steigung: `
        + 'Wo Messwerte auf der Straße fehlen – etwa unter einer Brücke –, setzt sich die Steigung fort, '
        + 'statt gerade überbrückt zu werden. Brücken, Tunnel, kurze Zufahrten und Wege, die zur Hälfte unter einer '
        + 'Brücke liegen, laufen wie bei „Robust“ gerade zwischen den Nachbarn. Wege, die über eine Kreuzung gerade '
        + 'weiterlaufen, knicken nicht.',
    };
  }
  m = /^netz(\d+(?:\.\d+)?)(?:_sigma(\d+(?:\.\d+)?))?(_ohne_trend)?$/.exec(name);
  if (m) {
    const ell = fmt(m[1]);
    if (m[3]) {
      return {
        label: `Netz ${ell} m`,
        rank: 10 + Number(m[1]) / 1000,
        info: `Netzglättung: eine Ausgleichsrechnung über alle Messpunkte des ganzen Netzes (alle 5 m). `
          + `Jede Kreuzung hat genau eine Höhe, Abweichungen werden auf etwa ${ell} m ausgeglichen. `
          + 'Brücken, Tunnel, kurze Zufahrten und Wege, die zur Hälfte unter einer Brücke liegen, laufen wie bei '
          + '„Robust“ als Gerade zwischen ihren Nachbarn.',
      };
    }
    const sigma = fmt(m[2] ?? 150);
    return {
      label: `Netz ${ell} m + Trend ${sigma} m`,
      rank: 20 + Number(m[1]) / 1000 + Number(m[2] ?? 150) / 1e6,
      info: `Netzglättung wie „Netz ${ell} m“, geglättet werden aber nur die Abweichungen von einem flächig `
        + `geglätteten Gelände (Gauß, σ ${sigma} m). Gleichmäßige Hänge bleiben so exakt; `
        + 'Senken unter Brücken stecken allerdings im Trend und ziehen das Ergebnis etwas mit.',
    };
  }
  m = /^trend(\d+(?:\.\d+)?)$/.exec(name);
  if (m) {
    return {
      label: `Trend ${fmt(m[1])} m`,
      rank: 30,
      info: `Nur das flächig geglättete Gelände (Gauß, σ ${fmt(m[1])} m), entlang des Wegs abgelesen. `
        + 'Ohne Netz; Brücken als Gerade zwischen den Enden.',
    };
  }
  if (name === 'valhalla') {
    return {
      label: 'Valhalla-artig',
      rank: 40,
      info: 'Wie der Router Valhalla: Rohhöhen alle 60 m, Wege unter 10 m bekommen 0 %. '
        + 'Brücken als Gerade zwischen den Enden.',
    };
  }
  if (name === 'roh') {
    return {
      label: 'Roh',
      rank: 50,
      info: 'Rohhöhen alle 5 m ohne jede Glättung. Zeigt, wie viel Rauschen im Höhenmodell steckt.',
    };
  }
  return { label: name, rank: 99, info: '' };
}

export function sortVariants(names) {
  return [...new Set(names)].sort((a, b) => describeVariant(a).rank - describeVariant(b).rank || a.localeCompare(b));
}
