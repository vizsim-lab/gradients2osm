export function decodeTerrariumElevation(red, green, blue) {
  return red * 256 + green + blue / 256 - 32768;
}

// Mapbox Terrain-RGB, also used by MapTiler: 0.1 m steps from -10 000 m.
export function decodeTerrainRgbElevation(red, green, blue) {
  return -10000 + (red * 65536 + green * 256 + blue) * 0.1;
}

// Globale Web-Mercator-Pixelkoordinate (Ursprung oben links; ein Pixel
// reicht von i bis i+1, sein Mittelpunkt liegt bei i + 0,5).
export function lonLatToGlobalPixel(lng, lat, zoom, tileSize) {
  const latitudeRadians = (lat * Math.PI) / 180;
  const scale = 2 ** zoom * tileSize;
  return {
    x: ((lng + 180) / 360) * scale,
    y: ((1 - Math.log(Math.tan(latitudeRadians) + 1 / Math.cos(latitudeRadians)) / Math.PI) / 2) * scale,
  };
}

export function lonLatToTileSample(lng, lat, zoom, tileSize) {
  const { x, y } = lonLatToGlobalPixel(lng, lat, zoom, tileSize);
  const tileX = Math.floor(x / tileSize);
  const tileY = Math.floor(y / tileSize);
  const pixelX = Math.min(tileSize - 1, Math.max(0, Math.floor(x - tileX * tileSize)));
  const pixelY = Math.min(tileSize - 1, Math.max(0, Math.floor(y - tileY * tileSize)));

  return { tileX, tileY, pixelX, pixelY };
}
