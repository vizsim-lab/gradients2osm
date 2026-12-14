import { lonLatToGlobalPixel } from './terrarium.js';
import { decodeElevation, tileUrlFor } from './demSources.js';
import { createLruPromiseCache } from '../utils/lruPromiseCache.js';

// Samples the live profile from the elevation model picked in the map menu
// (demSources.js). Each source brings its own tile size and profile zoom;
// tiles are decoded once into metres, so sampling does not care whether
// they were Terrarium or Terrain-RGB.
//
// A route needs about twice as many tiles at z14 as at z13. A 512 px tile is
// 1 MB of Float32 heights – 384 entries keep the last ~20 routes warm.
const TILE_CACHE_LIMIT = 384;

// `loadTile(source, z, x, y)` → { size, heights: Float32Array } can be
// replaced in tests; the default fetches and decodes in the browser.
export function createDemClient(initialSource, { loadTile = loadTileInBrowser } = {}) {
  let source = initialSource;
  const tileCache = createLruPromiseCache(TILE_CACHE_LIMIT);

  return {
    getSource: () => source,
    setSource(next) {
      if (next) source = next;
    },

    // Optional `signal` lets callers cancel the wait when the user hovers
    // on. We don't propagate the signal into the inner tile fetches because
    // those are shared via the LRU cache — letting them finish keeps the
    // cache warm for adjacent routes (the typical next hover).
    async sampleProfile(samples, { signal } = {}) {
      if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
      // A profile stays on one source even if the user switches mid-request
      const current = source;

      const elevationsPromise = Promise.all(
        samples.map((sample) => sampleElevationAtPoint(current, sample.lng, sample.lat))
      );

      if (!signal) {
        const elevations = await elevationsPromise;
        return { elevations, source: current };
      }

      const elevations = await new Promise((resolve, reject) => {
        const onAbort = () => reject(new DOMException('Aborted', 'AbortError'));
        signal.addEventListener('abort', onAbort, { once: true });
        elevationsPromise.then(
          (value) => { signal.removeEventListener('abort', onAbort); resolve(value); },
          (err)   => { signal.removeEventListener('abort', onAbort); reject(err); },
        );
      });
      return { elevations, source: current };
    },
  };

  // Bilinear between the four surrounding pixel centres; neighbours may lie
  // in the next tile.
  async function sampleElevationAtPoint(src, lng, lat) {
    const { x, y } = lonLatToGlobalPixel(lng, lat, src.profileZoom, src.tileSize);
    const u = x - 0.5;
    const v = y - 0.5;
    const x0 = Math.floor(u);
    const y0 = Math.floor(v);
    const fx = u - x0;
    const fy = v - y0;
    const [h00, h10, h01, h11] = await Promise.all([
      elevationAtPixel(src, x0, y0),
      elevationAtPixel(src, x0 + 1, y0),
      elevationAtPixel(src, x0, y0 + 1),
      elevationAtPixel(src, x0 + 1, y0 + 1),
    ]);
    return (h00 * (1 - fx) + h10 * fx) * (1 - fy) + (h01 * (1 - fx) + h11 * fx) * fy;
  }

  async function elevationAtPixel(src, px, py) {
    const size = src.tileSize;
    const tileX = Math.floor(px / size);
    const tileY = Math.floor(py / size);
    const tile = await getTile(src, tileX, tileY);
    // A source may answer with another size than announced: scale into it
    const scale = tile.size / size;
    const localX = Math.min(tile.size - 1, Math.floor((px - tileX * size) * scale));
    const localY = Math.min(tile.size - 1, Math.floor((py - tileY * size) * scale));
    return tile.heights[localY * tile.size + localX];
  }

  function getTile(src, tileX, tileY) {
    const zoom = src.profileZoom;
    const cacheKey = `${src.id}/${zoom}/${tileX}/${tileY}`;
    return tileCache.getOrCompute(cacheKey, () => loadTile(src, zoom, tileX, tileY));
  }
}

async function loadTileInBrowser(source, zoom, tileX, tileY) {
  const response = await fetch(tileUrlFor(source, zoom, tileX, tileY));
  if (!response.ok) {
    throw new Error(
      `${source.label}: Kachel ${zoom}/${tileX}/${tileY} konnte nicht geladen werden (HTTP ${response.status}).`
    );
  }

  const blob = await response.blob();
  const bitmap = await createBitmap(blob);
  const canvas = createRasterCanvas(bitmap.width, bitmap.height);
  const context = canvas.getContext('2d', { willReadFrequently: true });

  context.drawImage(bitmap, 0, 0);
  const rgba = context.getImageData(0, 0, bitmap.width, bitmap.height).data;
  return { size: bitmap.width, heights: decodeTile(source.encoding, rgba) };
}

export function decodeTile(encoding, rgba) {
  const heights = new Float32Array(rgba.length / 4);
  for (let i = 0, j = 0; i < heights.length; i += 1, j += 4) {
    heights[i] = decodeElevation(encoding, rgba[j], rgba[j + 1], rgba[j + 2]);
  }
  return heights;
}

async function createBitmap(blob) {
  if (typeof createImageBitmap === 'function') {
    // No colour-space or alpha conversion – the browser would otherwise alter
    // the encoded channels and with them the heights.
    return createImageBitmap(blob, { colorSpaceConversion: 'none', premultiplyAlpha: 'none' });
  }

  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error('Tile-Bitmap konnte nicht dekodiert werden.'));
    image.src = URL.createObjectURL(blob);
  });
}

function createRasterCanvas(width, height) {
  if (typeof OffscreenCanvas === 'function') {
    return new OffscreenCanvas(width, height);
  }

  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  return canvas;
}
