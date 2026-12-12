"""
Synthetische Testdaten: Terrarium-PMTiles im Mapterhorn-Layout und ein
kleines OSM-PBF mit Straße, Brücke, dicht gemapptem Way und kurzem Way.

Gelände: Ebene mit 2 % Anstieg nach Osten (ab LON0), ein 10 m tiefer Graben
unter der Brücke, kleines Rauschen und die Mapterhorn-Rundung je Zoomstufe.
"""

from __future__ import annotations

import io
import math
from collections import defaultdict
from pathlib import Path

import numpy as np

LON0, LAT0 = 13.37, 52.49
EAST_GRADE = 0.02
TRENCH_LON = (13.3955, 13.3975)
TRENCH_DEPTH = 10.0
M_PER_DEG_LON = 111_320.0 * math.cos(math.radians(LAT0))


def terrain(lon: np.ndarray, lat: np.ndarray, rng: np.random.Generator | None = None,
            noise_m: float = 0.05) -> np.ndarray:
    east_m = (lon - LON0) * M_PER_DEG_LON
    h = 40.0 + EAST_GRADE * east_m
    in_trench = (lon > TRENCH_LON[0]) & (lon < TRENCH_LON[1])
    h = h - np.where(in_trench, TRENCH_DEPTH, 0.0)
    if rng is not None and noise_m > 0:
        h = h + rng.normal(0.0, noise_m, size=h.shape)
    return h


def mapterhorn_round(h: np.ndarray, z: int) -> np.ndarray:
    factor = min(1.0, 2 ** (19 - z) / 256)
    return np.round(h / factor) * factor


def encode_terrarium_webp(h: np.ndarray) -> bytes:
    from PIL import Image

    v = h + 32768.0
    r = np.floor(v / 256.0)
    g = np.floor(v - r * 256.0)
    b = np.floor((v - r * 256.0 - g) * 256.0)
    rgb = np.stack([r, g, b], axis=-1).clip(0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(rgb, "RGB").save(buf, format="WEBP", lossless=True, exact=True)
    return buf.getvalue()


def tile_pixel_lonlat(z: int, x: int, y: int, size: int = 512):
    n = 2 ** z
    px = (x * size + np.arange(size) + 0.5) / (n * size)
    py = (y * size + np.arange(size) + 0.5) / (n * size)
    lon = px * 360.0 - 180.0
    lat = np.degrees(np.arctan(np.sinh(math.pi * (1 - 2 * py))))
    return np.meshgrid(lon, lat)


def lonlat_to_tile(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 2 ** z
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return x, y


def write_archive(path: Path, tiles: dict[tuple[int, int, int], bytes], bounds) -> None:
    from pmtiles.tile import Compression, TileType, zxy_to_tileid
    from pmtiles.writer import Writer

    with open(path, "wb") as fh:
        w = Writer(fh)
        for (z, x, y) in sorted(tiles, key=lambda k: zxy_to_tileid(*k)):
            w.write_tile(zxy_to_tileid(z, x, y), tiles[(z, x, y)])
        w.finalize(
            {
                "tile_type": TileType.WEBP,
                "tile_compression": Compression.NONE,
                "min_lon_e7": int(bounds[0] * 1e7), "min_lat_e7": int(bounds[1] * 1e7),
                "max_lon_e7": int(bounds[2] * 1e7), "max_lat_e7": int(bounds[3] * 1e7),
            },
            {"attribution": "synthetic test terrain", "encoding": "terrarium"},
        )


def make_dem_dir(out_dir: Path, bbox=(13.37, 52.47, 13.42, 52.51), zooms=(13, 14, 15),
                 noise_m: float = 0.05, seed: int = 7) -> Path:
    """Schreibt 6-x-y.pmtiles-Archive (z13+) wie bei Mapterhorn."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    per_archive: dict[str, dict] = defaultdict(dict)
    for z in zooms:
        x0, y0 = lonlat_to_tile(bbox[0], bbox[3], z)
        x1, y1 = lonlat_to_tile(bbox[2], bbox[1], z)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                lon, lat = tile_pixel_lonlat(z, x, y)
                h = mapterhorn_round(terrain(lon, lat, rng, noise_m), z)
                name = f"6-{x >> (z - 6)}-{y >> (z - 6)}.pmtiles"
                per_archive[name][(z, x, y)] = encode_terrarium_webp(h)
    for name, tiles in per_archive.items():
        write_archive(out_dir / name, tiles, bbox)
    return out_dir


def east_lon(meters: float) -> float:
    return LON0 + meters / M_PER_DEG_LON


def make_pbf(path: Path) -> dict[str, int]:
    """Schreibt das Test-PBF und gibt die Way-IDs nach Rolle zurück."""
    import osmium
    from osmium.osm import mutable

    nodes: list[tuple[int, float, float]] = []
    ways: list[tuple[int, list[int], dict]] = []
    nid = [1000]

    def node(lon, lat):
        nid[0] += 1
        nodes.append((nid[0], lon, lat))
        return nid[0]

    lat = LAT0 + 0.0003  # knapp nördlich der Archivgrenze y6=20/21
    # Way 1: 2 Knoten, 13.380 → 13.3955 (bis zum Brückenanfang)
    a = node(13.380, lat)
    b = node(TRENCH_LON[0] - 0.00005, lat)
    ways.append((1, [a, b], {"highway": "residential", "name": "Ost-West sparse"}))
    # Way 2: Brücke über den Graben
    c = node(TRENCH_LON[1] + 0.00005, lat)
    ways.append((2, [b, c], {"highway": "residential", "bridge": "yes", "layer": "1", "name": "Brücke"}))
    # Way 3: dicht gemappt (Knoten alle ~4 m), 13.3976 → 13.410
    lons = np.arange(TRENCH_LON[1] + 0.00005, 13.410, 4.0 / M_PER_DEG_LON)
    ids3 = [c] + [node(float(lo), lat) for lo in lons[1:]]
    ways.append((3, ids3, {"highway": "residential", "name": "Ost-West dense"}))
    # Way 4: Nord-Süd über die Archivgrenze, Gelände dort ohne N-S-Steigung
    lo4 = 13.405
    ids4 = [node(lo4, la) for la in np.linspace(52.480, 52.500, 6)]
    ways.append((4, ids4, {"highway": "tertiary", "name": "Nord-Süd flach"}))
    # Way 5: kurz (40 m Ost-West), 2 Knoten
    s0 = east_lon(1500.0)
    ids5 = [node(s0, 52.485), node(s0 + 40.0 / M_PER_DEG_LON, 52.485)]
    ways.append((5, ids5, {"highway": "service", "name": "kurz"}))

    if path.exists():
        path.unlink()
    with osmium.SimpleWriter(str(path)) as w:
        for i, lon, la in sorted(nodes):
            w.add_node(mutable.Node(id=i, location=(lon, la), version=1))
        for i, refs, tags in ways:
            w.add_way(mutable.Way(id=i, nodes=refs, tags=tags, version=1))
    return {"sparse": 1, "bridge": 2, "dense": 3, "flat": 4, "short": 5}
