// Elevation models for the relief layer, the 3D terrain and the live profile.
// The gradients in the tiles always come from the pipeline (Mapterhorn z14);
// picking another model here only changes what the map draws and where the
// live profile samples its heights.
//
// No DOM access: node --test imports this file.

import { decodeTerrainRgbElevation, decodeTerrariumElevation } from './terrarium.js';

export const DEFAULT_DEM_ID = 'mapterhorn';

const LINK = (href, text) => `<a href="${href}" target="_blank" rel="noreferrer">${text}</a>`;

const DEM_SOURCES = [
  {
    id: 'mapterhorn',
    label: 'Mapterhorn',
    note: 'In Deutschland die Laserscan-Geländemodelle der Länder, sonst Copernicus 30 m. Grundlage der Steigungen.',
    encoding: 'terrarium',
    tileUrl: 'https://tiles.mapterhorn.com/{z}/{x}/{y}.webp',
    tileJsonUrl: 'https://tiles.mapterhorn.com/tilejson.json',
    tileSize: 512,
    // Same zoom as the pipeline (way_gradients.py --dem-zoom 14), so the live
    // profile and the colouring come from the same data. 512 px tiles at z14
    // are about 2.9 m per pixel in Berlin.
    profileZoom: 14,
    attribution: `Höhen ${LINK('https://mapterhorn.com/attribution', 'Mapterhorn')}`,
  },
  {
    id: 'aws',
    label: 'AWS Terrain Tiles',
    note: 'Satellitendaten: in Deutschland SRTM (Radar, 2000), rund 30 m, teils mit Bebauung und Wald.',
    encoding: 'terrarium',
    tileUrl: 'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png',
    tileSize: 256,
    // The bucket stops at z15; a z16 request is a 404 without CORS headers.
    maxzoom: 15,
    // SRTM is about 30 m: z13 at 256 px is 11–12 m per pixel in Germany,
    // finer tiles only resample the same data and cost more requests.
    profileZoom: 13,
    attribution: `Höhen ${LINK('https://github.com/tilezen/joerd/blob/master/docs/attribution.md', 'Terrain Tiles')}`
      + ' (Mapzen; SRTM, GMTED2010: USGS; EU-DEM: Copernicus; ETOPO1: NOAA)',
  },
  {
    id: 'maptiler',
    label: 'MapTiler Terrain',
    note: 'Aus mehreren Höhenmodellen gemischt, rund 30 m, in einigen europäischen Ländern 5 m.',
    encoding: 'mapbox',
    tileUrl: 'https://api.maptiler.com/tiles/terrain-rgb-v2/{z}/{x}/{y}.webp?key={key}',
    tileJsonUrl: 'https://api.maptiler.com/tiles/terrain-rgb-v2/tiles.json?key={key}',
    tileSize: 512,
    // z12 at 512 px is about 12 m per pixel in Germany and keeps the free
    // plan's request budget for the relief layer.
    profileZoom: 12,
    // Shown only when data/config.json carries a key (repository variable
    // MAPTILER_KEY, written by the workflow „Karte veröffentlichen“).
    needsKey: 'maptilerKey',
    attribution: `Höhen ${LINK('https://www.maptiler.com/copyright/', '© MapTiler')}`,
  },
];

// The models this page can offer: MapTiler only with a key.
export function listDemSources(config = {}) {
  return DEM_SOURCES
    .filter((source) => !source.needsKey || Boolean(config[source.needsKey]))
    .map((source) => resolveSource(source, config));
}

// A requested id if it is on offer, otherwise the default.
export function resolveDemId(requested, config = {}) {
  const ids = listDemSources(config).map((source) => source.id);
  return ids.includes(requested) ? requested : DEFAULT_DEM_ID;
}

export function getDemSource(id, config = {}) {
  const sources = listDemSources(config);
  return sources.find((source) => source.id === id)
    ?? sources.find((source) => source.id === DEFAULT_DEM_ID);
}

export function tileUrlFor(source, z, x, y) {
  return source.tileUrl.replace('{z}', z).replace('{x}', x).replace('{y}', y);
}

export function decodeElevation(encoding, red, green, blue) {
  return encoding === 'mapbox'
    ? decodeTerrainRgbElevation(red, green, blue)
    : decodeTerrariumElevation(red, green, blue);
}

// Optional ./data/config.json from the Pages build, e.g. { "maptilerKey": "…" }.
export async function loadDemConfig(fetchImpl = globalThis.fetch) {
  try {
    const response = await fetchImpl('./data/config.json', { cache: 'no-cache' });
    if (!response.ok) return {};
    const config = await response.json();
    return config && typeof config === 'object' ? config : {};
  } catch {
    return {};
  }
}

function resolveSource(source, config) {
  if (!source.needsKey) return { ...source };
  const key = encodeURIComponent(String(config[source.needsKey]));
  return {
    ...source,
    tileUrl: source.tileUrl.replace('{key}', key),
    tileJsonUrl: source.tileJsonUrl?.replace('{key}', key),
  };
}
