import { decodeTerrariumElevation, lonLatToGlobalPixel } from './terrarium.js';
import { createLruPromiseCache } from '../utils/lruPromiseCache.js';

// Z14 + 512px-Kacheln ≈ 2,9 m Pixel in Berlin. Mapterhorn rundet die Höhen je
// Zoomstufe (z13: 25 cm, z14: 12,5 cm). Auf z13 erzeugte allein diese Rundung
// bei 10 m Sample-Abstand rund 1 % Steigungsrauschen, auf z14 ist es die Hälfte.
// Gleiche Stufe wie die Pipeline (way_gradients.py --dem-zoom 14), damit
// Profil und Einfärbung aus denselben Daten kommen.
const TILE_ZOOM = 14;
const TILE_SIZE = 512;
const TILE_ENDPOINT = 'https://tiles.mapterhorn.com';
// Eine Route braucht auf z14 etwa doppelt so viele Kacheln wie auf z13. Jeder
// Eintrag ist ein ImageData-Puffer (~1 MB) – 384 hält die letzten ~20 Routen warm.
const TILE_CACHE_LIMIT = 384;

export function createMapterhornClient() {
  const tileCache = createLruPromiseCache(TILE_CACHE_LIMIT);

  return {
    // Optional `signal` lets callers cancel the wait when the user hovers
    // on. We don't propagate the signal into the inner tile fetches because
    // those are shared via the LRU cache — letting them finish keeps the
    // cache warm for adjacent routes (the typical next hover).
    async sampleProfile(samples, { signal } = {}) {
      if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');

      const elevationsPromise = Promise.all(
        samples.map((sample) => sampleElevationAtPoint(sample.lng, sample.lat))
      );

      if (!signal) {
        const elevations = await elevationsPromise;
        return { elevations };
      }

      const elevations = await new Promise((resolve, reject) => {
        const onAbort = () => reject(new DOMException('Aborted', 'AbortError'));
        signal.addEventListener('abort', onAbort, { once: true });
        elevationsPromise.then(
          (value) => { signal.removeEventListener('abort', onAbort); resolve(value); },
          (err)   => { signal.removeEventListener('abort', onAbort); reject(err); },
        );
      });
      return { elevations };
    },
  };

  // Bilinear zwischen den vier umliegenden Pixelmittelpunkten; Nachbarpixel
  // dürfen in der Nachbarkachel liegen.
  async function sampleElevationAtPoint(lng, lat) {
    const { x, y } = lonLatToGlobalPixel(lng, lat, TILE_ZOOM, TILE_SIZE);
    const u = x - 0.5;
    const v = y - 0.5;
    const x0 = Math.floor(u);
    const y0 = Math.floor(v);
    const fx = u - x0;
    const fy = v - y0;
    const [h00, h10, h01, h11] = await Promise.all([
      elevationAtPixel(x0, y0),
      elevationAtPixel(x0 + 1, y0),
      elevationAtPixel(x0, y0 + 1),
      elevationAtPixel(x0 + 1, y0 + 1),
    ]);
    return (h00 * (1 - fx) + h10 * fx) * (1 - fy) + (h01 * (1 - fx) + h11 * fx) * fy;
  }

  async function elevationAtPixel(px, py) {
    const tileX = Math.floor(px / TILE_SIZE);
    const tileY = Math.floor(py / TILE_SIZE);
    const tile = await getTile(tileX, tileY);
    const localX = px - tileX * TILE_SIZE;
    const localY = py - tileY * TILE_SIZE;
    const offset = (localY * tile.size + localX) * 4;
    return decodeTerrariumElevation(
      tile.imageData[offset],
      tile.imageData[offset + 1],
      tile.imageData[offset + 2],
    );
  }

  function getTile(tileX, tileY) {
    const cacheKey = `${TILE_ZOOM}/${tileX}/${tileY}`;
    return tileCache.getOrCompute(cacheKey, () => loadTile(TILE_ZOOM, tileX, tileY));
  }

  async function loadTile(zoom, tileX, tileY) {
    const response = await fetch(`${TILE_ENDPOINT}/${zoom}/${tileX}/${tileY}.webp`);
    if (!response.ok) {
      throw new Error(`Mapterhorn tile ${zoom}/${tileX}/${tileY} konnte nicht geladen werden.`);
    }

    const blob = await response.blob();
    const bitmap = await createBitmap(blob);
    const canvas = createRasterCanvas(bitmap.width, bitmap.height);
    const context = canvas.getContext('2d', { willReadFrequently: true });

    context.drawImage(bitmap, 0, 0);
    const imageData = context.getImageData(0, 0, bitmap.width, bitmap.height).data;

    return {
      size: bitmap.width,
      imageData,
    };
  }
}

async function createBitmap(blob) {
  if (typeof createImageBitmap === 'function') {
    // Keine Farbraum-/Alpha-Konvertierung – sonst verfälscht der Browser die
    // Terrarium-Kanäle und damit die Höhen.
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
