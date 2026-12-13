// Reine Analysefunktionen der Viz (ohne Browser): node --test viz/tests/*.test.mjs
import assert from 'node:assert/strict';
import test from 'node:test';
const base = new URL('../js/', import.meta.url).href;
// appState importiert variants.js – beides ohne DOM nutzbar
const m = await import(`${base}analysis/analysisData.js`);

test('Wege sammeln, ordnen, Fehlerbilder zählen', () => {
  const line = (coords) => ({ type: 'LineString', coordinates: coords });
  const feats = [
    { regionId: 'b', properties: { osm_id: '1', length_m: 25, gradient_wh_pct: 12.5, underpass_kind: 'Bahn' }, geometry: line([[13.0, 52.0], [13.0003, 52.0]]) },
    { regionId: 'b', properties: { osm_id: '1', length_m: 25, gradient_wh_pct: 12.5, underpass_kind: 'Bahn' }, geometry: line([[13.0003, 52.0], [13.0004, 52.0]]) },
    { regionId: 'b', properties: { osm_id: '2', length_m: 40, gradient_wh_pct: 8.0, is_bridge_adjacent: true, grade_uncert_pct: 2.5 }, geometry: line([[13.001, 52.0], [13.002, 52.0]]) },
    { regionId: 'b', properties: { osm_id: '3', length_m: 30, gradient_wh_pct: 7.0, netz15_ohne_trend_gradient_pct: 1.0 }, geometry: line([[13.003, 52.0], [13.004, 52.0]]) },
    { regionId: 'b', properties: { osm_id: '4', length_m: 200, gradient_wh_pct: 9.0 }, geometry: line([[13.005, 52.0], [13.006, 52.0]]) },
    { regionId: 'b', properties: { osm_id: '5', length_m: 20, gradient_wh_pct: 3.0 }, geometry: line([[14.0, 53.0], [14.001, 53.0]]) },
  ];
  const ways = m.collectWays(feats, [12.9, 51.9, 13.1, 52.1]);
  assert.equal(ways.length, 4, 'Dubletten zusammengelegt, Way 5 außerhalb');
  assert.deepEqual(ways.find((w) => w.osmId === 1).bbox, [13.0, 52.0, 13.0004, 52.0]);
  const r = m.rankSteep(ways, { metric: 'gradient_wh_pct', maxLength: 60, minGrade: 6 });
  assert.deepEqual(r.top.map((w) => w.osmId), [1, 2, 3]);
  assert.equal(r.candidates, 3);
  const counts = Object.fromEntries(r.counts.map((c) => [c.id, c.count]));
  assert.deepEqual(counts, { unter_bahn: 1, an_bruecke: 1, unsicher: 1, ohne: 1 });
  assert.deepEqual(m.rankSteep(ways, { metric: 'gradient_wh_pct', category: 'ohne' }).top.map((w) => w.osmId), [3]);
  const d = m.rankDifferences(ways, { metricA: 'gradient_wh_pct', metricB: 'netz15_ohne_trend_gradient_pct' });
  assert.equal(d.top.length, 1);
  assert.equal(d.top[0].value, 6.0);
  assert.deepEqual(m.parseIntervals('12.0-36.0;80.5-95'), [[12, 36], [80.5, 95]]);
  assert.deepEqual(m.placeIntervals([[0, 10]], { pipelineLength: 100, drawnLength: 50, offset: 20, reversed: true }), [[65, 70]]);
});

test('Vergleich überspringt Bauwerke bei klassischen Kenngrößen', () => {
  const ways = [
    { key: 'a', osmId: 1, regionId: 'r', bbox: [0, 0, 0, 0], properties: { gradient_wh_pct: 3.4, gradient_abs_avg_pct: 0, is_bridge_or_tunnel: true, length_m: 60 } },
    { key: 'b', osmId: 2, regionId: 'r', bbox: [0, 0, 0, 0], properties: { gradient_wh_pct: 1.0, gradient_abs_avg_pct: 4.0, length_m: 20 } },
  ];
  const d = m.rankDifferences(ways, { metricA: 'gradient_wh_pct', metricB: 'gradient_abs_avg_pct' });
  assert.deepEqual(d.top.map((w) => w.osmId), [2]);
});

test('Analyse-Datei der Region: URL, Wege und Prüflisten', () => {
  assert.equal(m.analysisUrlFor('pmtiles://./data/berlin_v03.mlt.pmtiles'), './data/berlin_v03.analyse.json');
  assert.equal(m.analysisUrlFor('pmtiles://https://x.de/a/b.pmtiles'), 'https://x.de/a/b.analyse.json');
  const doc = {
    felder: ['osm_id', 'gradient_wh_pct', 'length_m', 'underpass_kind', 'bbox'],
    wege: [[7, 9.5, 20.0, 'Bahn', [13.1, 52.1, 13.2, 52.2]], [8, null, 40.0, null, [13.3, 52.3, 13.4, 52.4]]],
    pruefung: {
      kreuzungen: [{ a: 1, b: 2, hw_a: 'residential', hw_b: 'tertiary', layer: 0, lon: 13.4, lat: 52.5 }],
      hoehenspruenge: [{ node: 9, jump_m: 2.5, way_tief: 3, way_hoch: 4, ways: 3, hw_tief: 'residential', hw_hoch: 'primary', lon: 13.5, lat: 52.6 }],
      bauwerke_zu_steil: [{ way: 5, net_pct: -14.2, length_m: 30, highway: 'primary', lon: 13.6, lat: 52.7 }],
    },
  };
  const ways = m.waysFromAnalysis(doc, 'r');
  assert.equal(ways.length, 2);
  assert.deepEqual(ways[0].bbox, [13.1, 52.1, 13.2, 52.2]);
  assert.equal(ways[0].properties.underpass_kind, 'Bahn');
  assert.ok(!('gradient_wh_pct' in ways[1].properties), 'null-Werte fehlen wie in den Kacheln');
  const top = m.rankSteep(ways, { metric: 'gradient_wh_pct', maxLength: 60, minGrade: 6 }).top;
  assert.deepEqual(top.map((w) => w.osmId), [7]);
  const k = m.checkEntries(doc, 'r', 'kreuzungen');
  assert.equal(k[0].osmId, 1);
  assert.ok(m.inBounds(k[0], [13.3, 52.4, 13.5, 52.6]) && !m.inBounds(k[0], [13.0, 52.0, 13.1, 52.1]));
  const j = m.checkEntries(doc, 'r', 'hoehenspruenge');
  assert.equal(j[0].value, 2.5);
  assert.equal(j[0].osmId, 3);
  const b = m.checkEntries(doc, 'r', 'bauwerke_zu_steil');
  assert.equal(b[0].value, 14.2);
  assert.equal(b[0].net, -14.2);
});
