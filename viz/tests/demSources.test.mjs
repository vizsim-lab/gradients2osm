// Elevation models and the live-profile client, without a browser:
// node --test viz/tests/*.test.mjs
import assert from 'node:assert/strict';
import test from 'node:test';
const base = new URL('../js/', import.meta.url).href;
const sources = await import(`${base}elevation/demSources.js`);
const { createDemClient, decodeTile } = await import(`${base}elevation/demClient.js`);
const { lonLatToGlobalPixel } = await import(`${base}elevation/terrarium.js`);

test('Terrarium and Terrain-RGB decode to metres', () => {
  assert.equal(sources.decodeElevation('terrarium', 128, 0, 0), 0);
  assert.equal(sources.decodeElevation('terrarium', 128, 34, 128), 34.5);
  // -10000 + 100000 * 0.1 = 0 m
  assert.equal(sources.decodeElevation('mapbox', 1, 134, 160), 0);
  assert.ok(Math.abs(sources.decodeElevation('mapbox', 1, 135, 250) - 34.6) < 1e-9);
  const heights = decodeTile('terrarium', Uint8ClampedArray.from([128, 0, 0, 255, 128, 1, 0, 255]));
  assert.deepEqual(Array.from(heights), [0, 1]);
});

test('MapTiler only with a key, the key URL-encoded in both URLs', () => {
  assert.deepEqual(sources.listDemSources().map((s) => s.id), ['mapterhorn', 'aws']);
  const withKey = sources.listDemSources({ maptilerKey: 'a b&c' });
  assert.deepEqual(withKey.map((s) => s.id), ['mapterhorn', 'aws', 'maptiler']);
  const maptiler = withKey.find((s) => s.id === 'maptiler');
  assert.ok(maptiler.tileUrl.endsWith('.webp?key=a%20b%26c'));
  assert.ok(maptiler.tileJsonUrl.endsWith('tiles.json?key=a%20b%26c'));
  assert.equal(sources.tileUrlFor(sources.getDemSource('aws'), 13, 4402, 2686),
    'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/13/4402/2686.png');
});

test('Unknown or unavailable models fall back to Mapterhorn', () => {
  assert.equal(sources.resolveDemId('aws'), 'aws');
  assert.equal(sources.resolveDemId('maptiler'), 'mapterhorn');
  assert.equal(sources.resolveDemId('maptiler', { maptilerKey: 'k' }), 'maptiler');
  assert.equal(sources.resolveDemId(null), 'mapterhorn');
  assert.equal(sources.resolveDemId('gibtsnicht'), 'mapterhorn');
  assert.equal(sources.getDemSource('maptiler').id, 'mapterhorn');
});

test('Every model has what the map and the profile need', () => {
  for (const s of sources.listDemSources({ maptilerKey: 'k' })) {
    assert.ok(['terrarium', 'mapbox'].includes(s.encoding), s.id);
    assert.ok(s.tileUrl.includes('{z}') && s.tileUrl.includes('{x}') && s.tileUrl.includes('{y}'), s.id);
    assert.ok(Number.isInteger(s.profileZoom) && s.profileZoom > 0, s.id);
    assert.ok([256, 512].includes(s.tileSize), s.id);
    assert.ok(s.tileJsonUrl || Number.isInteger(s.maxzoom), `${s.id}: zoom range`);
    assert.ok(s.label && s.note && s.attribution, s.id);
  }
});

test('Config file: optional, broken or missing means no key', async () => {
  const ok = await sources.loadDemConfig(async () => ({ ok: true, json: async () => ({ maptilerKey: 'k' }) }));
  assert.deepEqual(ok, { maptilerKey: 'k' });
  assert.deepEqual(await sources.loadDemConfig(async () => ({ ok: false })), {});
  assert.deepEqual(await sources.loadDemConfig(async () => { throw new Error('offline'); }), {});
  assert.deepEqual(await sources.loadDemConfig(async () => ({ ok: true, json: async () => null })), {});
});

// Heights as a plane in global pixel coordinates: bilinear sampling must give
// it back exactly, also where the four pixels sit in different tiles.
function planeSource(id, { tileSize = 4, profileZoom = 3, offset = 0 } = {}) {
  return { id, label: id, encoding: 'terrarium', tileUrl: '{z}/{x}/{y}', tileSize, profileZoom, offset };
}
function planeLoader(calls) {
  return async (source, z, tx, ty) => {
    calls.push(`${source.id}/${z}/${tx}/${ty}`);
    const size = source.tileSize;
    const heights = new Float32Array(size * size);
    for (let py = 0; py < size; py += 1) {
      for (let px = 0; px < size; px += 1) {
        const gx = tx * size + px + 0.5;
        const gy = ty * size + py + 0.5;
        heights[py * size + px] = source.offset + 2 * gx + 3 * gy;
      }
    }
    return { size, heights };
  };
}

test('Profile samples follow the chosen model, across tile edges', async () => {
  const calls = [];
  const a = planeSource('a');
  const b = planeSource('b', { tileSize: 8, profileZoom: 2, offset: 100 });
  const client = createDemClient(a, { loadTile: planeLoader(calls) });
  // Points on a tile corner (global pixel 4,4 at z3 with 4 px tiles) and inside a tile
  const corner = { lng: -180 + (4 / 32) * 360, lat: latForGlobalY(4, 3, 4) };
  const inner = { lng: -180 + (9.3 / 32) * 360, lat: latForGlobalY(6.7, 3, 4) };
  const expect = (src, p) => {
    const { x, y } = lonLatToGlobalPixel(p.lng, p.lat, src.profileZoom, src.tileSize);
    return src.offset + 2 * x + 3 * y;
  };

  const ra = await client.sampleProfile([corner, inner]);
  assert.equal(ra.source.id, 'a');
  ra.elevations.forEach((h, i) => assert.ok(Math.abs(h - expect(a, [corner, inner][i])) < 1e-3, `a ${i}: ${h}`));
  assert.ok(calls.some((c) => c === 'a/3/0/0') && calls.some((c) => c === 'a/3/1/1'), 'corner reads four tiles');

  client.setSource(b);
  const rb = await client.sampleProfile([corner, inner]);
  assert.equal(rb.source.id, 'b');
  rb.elevations.forEach((h, i) => assert.ok(Math.abs(h - expect(b, [corner, inner][i])) < 1e-3, `b ${i}: ${h}`));
  assert.ok(calls.every((c) => c.startsWith('a/3/') || c.startsWith('b/2/')), 'own zoom per model');

  // Cached per model: a second round costs no tile loads
  const before = calls.length;
  client.setSource(a);
  await client.sampleProfile([corner, inner]);
  assert.equal(calls.length, before);
});

test('A profile stays on the model it started with', async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const calls = [];
  const loader = planeLoader(calls);
  const a = planeSource('a');
  const client = createDemClient(a, { loadTile: async (...args) => { await gate; return loader(...args); } });
  const pending = client.sampleProfile([{ lng: 10, lat: 50 }]);
  client.setSource(planeSource('b', { offset: 100 }));
  release();
  const result = await pending;
  assert.equal(result.source.id, 'a');
  assert.ok(calls.every((c) => c.startsWith('a/')));
});

function latForGlobalY(globalY, zoom, tileSize) {
  const n = Math.PI - (2 * Math.PI * globalY) / (2 ** zoom * tileSize);
  return (180 / Math.PI) * Math.atan(Math.sinh(n));
}
