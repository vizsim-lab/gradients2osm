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
