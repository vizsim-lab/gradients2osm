// Analyse im Kartenausschnitt: Ways aus den geladenen Kacheln einsammeln,
// nach einer Kenngröße ordnen und nach Fehlerbildern zählen. Reine
// Funktionen ohne Karte, damit sie sich einzeln prüfen lassen.

import { UNCERTAIN_MIN_PCT } from '../state/appState.js';

// Ab dieser Zoomstufe stecken alle Straßenklassen in den Kacheln (darunter nur
// Haupt- bzw. Wohnstraßen, siehe build_pmtiles.sh) – die Listen sind dann vollständig.
export const ANALYSIS_FULL_ZOOM = 13;
export const ANALYSIS_TOP_N = 15;

export function readNumber(value) {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

export function readFlag(value) {
  return value === true || value === 1 || value === '1' || value === 'true';
}

// Fehlerbilder aus den Kachel-Feldern. Ein Way kann mehrere haben.
export const CATEGORIES = [
  {
    id: 'unter_bahn',
    label: 'unter Bahnbrücke',
    info: 'Eine Bahnbrücke kreuzt den Weg ohne gemeinsamen Knoten; das Stück unter dem Deck zählt nicht.',
    test: (p) => p.underpass_kind === 'Bahn',
  },
  {
    id: 'unter_bruecke',
    label: 'unter anderer Brücke',
    info: 'Straßen-, Fuß- oder sonstige Brücke über dem Weg.',
    test: (p) => Boolean(p.underpass_kind) && p.underpass_kind !== 'Bahn',
  },
  {
    id: 'an_bruecke',
    label: 'an Brücke/Tunnel',
    info: 'Endet an einer Brücke oder einem Tunnel oder liegt nahe an deren Ende.',
    test: (p) => readFlag(p.is_bridge_adjacent),
  },
  {
    id: 'bauwerk',
    label: 'Brücke/Tunnel',
    info: 'Selbst Brücke, Tunnel oder überdeckt; Höhen zwischen den Enden interpoliert.',
    test: (p) => readFlag(p.is_bridge_or_tunnel),
  },
  {
    id: 'unsicher',
    label: `unsicher (± ≥ ${UNCERTAIN_MIN_PCT} %)`,
    info: 'Der Wert ändert sich stark, wenn der Weg 3 m daneben läge (Böschung, Wand, Damm).',
    test: (p) => (readNumber(p.grade_uncert_pct) ?? 0) >= UNCERTAIN_MIN_PCT,
  },
  {
    id: 'verankert',
    label: 'verankert/interpoliert',
    info: 'Kurzer Weg an den Höhen der Nachbarn verankert oder wie eine Brückenzufahrt interpoliert.',
    test: (p) => readFlag(p.is_anchored),
  },
];

const NO_CATEGORY = {
  id: 'ohne',
  label: 'ohne Auffälligkeit',
  info: 'Keins der Merkmale oben – hier lohnt der Blick ins Rohprofil am meisten.',
};

export function categoriesOf(properties) {
  return CATEGORIES.filter((c) => c.test(properties)).map((c) => c.id);
}

function bboxOfGeometry(geometry) {
  if (!geometry) return null;
  let west = Infinity; let south = Infinity; let east = -Infinity; let north = -Infinity;
  const visit = (coords) => {
    for (const c of coords) {
      if (typeof c[0] === 'number') {
        if (c[0] < west) west = c[0];
        if (c[0] > east) east = c[0];
        if (c[1] < south) south = c[1];
        if (c[1] > north) north = c[1];
      } else {
        visit(c);
      }
    }
  };
  if (geometry.type === 'LineString') visit(geometry.coordinates);
  else if (geometry.type === 'MultiLineString') visit(geometry.coordinates);
  else return null;
  return Number.isFinite(west) ? [west, south, east, north] : null;
}

function intersects(a, b) {
  return a[0] <= b[2] && a[2] >= b[0] && a[1] <= b[3] && a[3] >= b[1];
}

// features: [{ regionId, properties, geometry }] aus querySourceFeatures.
// Gleiche Ways aus mehreren Kacheln (und Zoomstufen) werden zusammengelegt;
// es bleiben die, die den Ausschnitt [west, south, east, north] berühren.
export function collectWays(features, viewBounds) {
  const byKey = new Map();
  for (const f of features) {
    const osmId = readNumber(f.properties?.osm_id);
    if (osmId === null) continue;
    const bbox = bboxOfGeometry(f.geometry);
    if (!bbox) continue;
    const key = `${f.regionId}:${osmId}`;
    const known = byKey.get(key);
    if (known) {
      known.bbox = [
        Math.min(known.bbox[0], bbox[0]), Math.min(known.bbox[1], bbox[1]),
        Math.max(known.bbox[2], bbox[2]), Math.max(known.bbox[3], bbox[3]),
      ];
    } else {
      byKey.set(key, { key, osmId, regionId: f.regionId, properties: f.properties, bbox });
    }
  }
  const ways = [];
  for (const way of byKey.values()) {
    if (!viewBounds || intersects(way.bbox, viewBounds)) ways.push(way);
  }
  return ways;
}

// Kurze, steile Ways nach der gewählten Kenngröße: Kandidaten sind Ways unter
// maxLength mit Wert ≥ minGrade. Gezählt wird je Fehlerbild; die Liste zeigt
// die steilsten (optional nur eines Fehlerbilds).
export function rankSteep(ways, { metric, maxLength = 60, minGrade = 6, category = null, topN = ANALYSIS_TOP_N }) {
  const candidates = [];
  let withValue = 0;
  for (const way of ways) {
    const value = readNumber(way.properties[metric]);
    if (value === null) continue;
    const length = readNumber(way.properties.length_m);
    if (maxLength !== null && (length === null || length >= maxLength)) continue;
    withValue += 1;
    if (value < minGrade) continue;
    candidates.push({ ...way, value, length, categories: categoriesOf(way.properties) });
  }
  const counts = countCategories(candidates);
  const filtered = category
    ? candidates.filter((c) => (category === NO_CATEGORY.id ? c.categories.length === 0 : c.categories.includes(category)))
    : candidates;
  filtered.sort((a, b) => b.value - a.value);
  return { considered: withValue, candidates: candidates.length, counts, top: filtered.slice(0, topN) };
}

export function countCategories(items) {
  const counts = [];
  for (const cat of [...CATEGORIES, NO_CATEGORY]) {
    const n = cat === NO_CATEGORY
      ? items.filter((i) => i.categories.length === 0).length
      : items.filter((i) => i.categories.includes(cat.id)).length;
    if (n > 0) counts.push({ id: cat.id, label: cat.label, info: cat.info, count: n });
  }
  return counts;
}

// Die klassischen Kenngrößen setzen Brücken und Tunnel auf 0 (Kompatibilität) –
// ein Vergleich mit ihnen sagt dort nichts.
const ZERO_ON_STRUCTURES = new Set(['gradient_abs_avg_pct', 'gradient_smooth_pct', 'gradient_endpoint_pct']);

// Wo liegen zwei Kenngrößen am weitesten auseinander? Dort steckt meist ein Fehler.
export function rankDifferences(ways, { metricA, metricB, maxLength = null, topN = ANALYSIS_TOP_N }) {
  const rows = [];
  const skipStructures = ZERO_ON_STRUCTURES.has(metricA) || ZERO_ON_STRUCTURES.has(metricB);
  for (const way of ways) {
    if (skipStructures && readFlag(way.properties.is_bridge_or_tunnel)) continue;
    const a = readNumber(way.properties[metricA]);
    const b = readNumber(way.properties[metricB]);
    if (a === null || b === null) continue;
    const length = readNumber(way.properties.length_m);
    if (maxLength !== null && (length === null || length >= maxLength)) continue;
    rows.push({ ...way, a, b, value: Math.abs(a - b), length, categories: categoriesOf(way.properties) });
  }
  rows.sort((x, y) => y.value - x.value);
  return { considered: rows.length, top: rows.slice(0, topN) };
}

// "12.0-36.0;80.5-95.0" (Meter ab Way-Anfang, way_gradients.py dem_masked_iv)
export function parseIntervals(text) {
  if (typeof text !== 'string' || !text.trim()) return [];
  const out = [];
  for (const part of text.split(';')) {
    const [a, b] = part.split('-').map(Number);
    if (Number.isFinite(a) && Number.isFinite(b) && b > a) out.push([a, b]);
  }
  return out;
}

// Abschnitte eines Ways auf die Strecke im Profil legen: Länge angleichen
// (Kachelgeometrie vs. Pipeline), bei umgedrehtem Way spiegeln, verschieben.
export function placeIntervals(intervals, { pipelineLength, drawnLength, offset = 0, reversed = false }) {
  if (!intervals.length || !(drawnLength > 0)) return [];
  const k = pipelineLength > 0 ? drawnLength / pipelineLength : 1;
  return intervals.map(([a, b]) => {
    const lo = Math.max(0, Math.min(drawnLength, a * k));
    const hi = Math.max(0, Math.min(drawnLength, b * k));
    return reversed ? [offset + drawnLength - hi, offset + drawnLength - lo] : [offset + lo, offset + hi];
  }).filter(([a, b]) => b > a);
}

// ── Analyse-Datei der ganzen Region (analysis_export.py) ───────────────────

// Neben den Kacheln: <name>.mlt.pmtiles → <name>.analyse.json
export function analysisUrlFor(tileUrl) {
  return tileUrl.replace(/^pmtiles:\/\//, '').replace(/(\.mlt)?\.pmtiles(\?.*)?$/, '.analyse.json');
}

// Kompakte Zeilen ("felder" + "wege") in dieselbe Form wie die Kachel-Wege
export function waysFromAnalysis(doc, regionId) {
  const fields = doc?.felder ?? [];
  const iBbox = fields.indexOf('bbox');
  const iId = fields.indexOf('osm_id');
  if (iBbox < 0 || iId < 0) return [];
  return (doc.wege ?? []).map((row) => {
    const properties = {};
    fields.forEach((f, i) => {
      if (i !== iBbox && row[i] !== null && row[i] !== undefined) properties[f] = row[i];
    });
    const osmId = Number(row[iId]);
    return { key: `${regionId}:${osmId}`, osmId, regionId, properties, bbox: row[iBbox] };
  });
}

// OSM-Prüfung als Listeneinträge (Lage als kleiner Ausschnitt um den Punkt)
export const CHECKS = [
  {
    id: 'kreuzungen',
    label: 'Kreuzungen ohne Knoten',
    info: 'Zwei Straßen kreuzen sich, ohne verbunden zu sein, und keine ist Brücke oder Tunnel. Auf gleichem layer '
      + 'fehlt meist ein Kreuzungsknoten oder ein bridge/tunnel-Tag, auf verschiedenem layer das Bauwerk-Tag – '
      + 'dann rechnet die obere Straße mit dem Gelände der unteren.',
  },
  {
    id: 'hoehenspruenge',
    label: 'Höhensprünge an Knoten',
    info: 'Die geglätteten Profile der Wege an einem Knoten enden auf verschiedenen Höhen. Typisch für fehlende '
      + 'Brücken- oder Tunnel-Tags, Rampen, Böschungen und Fehler im Höhenmodell.',
  },
  {
    id: 'bauwerke_zu_steil',
    label: 'zu steile Brücken/Tunnel',
    info: 'Die Interpolation zwischen den Anschlüssen wäre steiler als 10 %, deshalb ohne Wert. Meist hängt ein Ende '
      + 'in OSM auf der falschen Ebene.',
  },
  {
    id: 'zu_steil_fuer_klasse',
    label: 'zu steil für die Straßenklasse',
    info: 'Kurze Wege, die steiler sind, als ihre Straßenklasse erlaubt (motorway/trunk 8 %, primary/secondary 12 %, '
      + 'tertiary 18 %), und auch zwischen ihren Nachbarn zu steil wären, deshalb ohne Wert. Typisch für Rampen '
      + 'zwischen zwei Ebenen eines Knotens oder Wege an einer Mauer.',
  },
];

const POINT_PAD = 0.0004;

export function checkEntries(doc, regionId, checkId) {
  const list = doc?.pruefung?.[checkId] ?? [];
  return list.map((c, i) => {
    const bbox = [c.lon - POINT_PAD, c.lat - POINT_PAD / 1.6, c.lon + POINT_PAD, c.lat + POINT_PAD / 1.6];
    if (checkId === 'kreuzungen') {
      return { key: `${regionId}:k${i}`, regionId, osmId: c.a, other: c.b, lon: c.lon, lat: c.lat, bbox,
        value: null, hwA: c.hw_a, hwB: c.hw_b, layer: c.layer, layerB: c.layer_b ?? c.layer,
        properties: { highway: c.hw_a } };
    }
    if (checkId === 'hoehenspruenge') {
      return { key: `${regionId}:n${c.node}`, regionId, osmId: c.way_tief, other: c.way_hoch, node: c.node,
        lon: c.lon, lat: c.lat, bbox, value: c.jump_m, hwA: c.hw_tief, hwB: c.hw_hoch, ways: c.ways,
        properties: { highway: c.hw_tief } };
    }
    if (checkId === 'zu_steil_fuer_klasse') {
      return { key: `${regionId}:c${c.way}`, regionId, osmId: c.way, lon: c.lon, lat: c.lat, bbox,
        value: c.pct, between: c.interp_pct, limit: c.limit_pct, length: c.length_m, hwA: c.highway,
        properties: { highway: c.highway, length_m: c.length_m } };
    }
    return { key: `${regionId}:b${c.way}`, regionId, osmId: c.way, lon: c.lon, lat: c.lat, bbox,
      value: Math.abs(c.net_pct), net: c.net_pct, length: c.length_m, hwA: c.highway,
      properties: { highway: c.highway, length_m: c.length_m } };
  });
}

export function inBounds(entry, bounds) {
  if (!bounds) return true;
  return entry.lon >= bounds[0] && entry.lon <= bounds[2] && entry.lat >= bounds[1] && entry.lat <= bounds[3];
}
