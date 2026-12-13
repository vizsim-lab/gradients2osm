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


M_PER_DEG_LAT = 111_320.0

# Szenarien für kurze Links (nur östlich von 13.411 und südlich von 52.489,
# damit die übrigen Tests unberührt bleiben):
# (a) Senke unter einem kurzen Link zwischen zwei langen, ebenen Ways
PIT = dict(lon=13.4130, lat=52.4790 + 14.0 / M_PER_DEG_LAT, sigma_m=4.0, depth_m=1.5)
# (b) echte Stufe von 4 m, über die ein kurzer Rampen-Link führt
STEP = dict(lon=(13.4150, 13.4170), lat=(52.4848, 52.4851), height_m=4.0)
# (c) Graben unter einer Brücke, deren Ende 5,6 m neben einem Straßenende liegt
GAP = dict(lon=(13.4170, 13.4180), lat=(52.480004, 52.48060), depth_m=8.0)
# (d) Brückenende in OSM 3 m zu früh: der Graben reicht in die 20-m-Zufahrt hinein
GAP2 = dict(lon=(13.4135, 13.4145), lat=(52.48003, 52.48075), depth_m=8.0)
# (e) Trog mit senkrechten Wänden (Unterführung): ein kurzer Way läuft 2 m
#     neben der Westwand entlang – das Profil hängt davon ab, wo genau er liegt.
TROUGH = dict(lon=(13.4185, 13.4195), lat=(52.4875, 52.4882), depth_m=6.0)
# (f) Buckel im DGM unter einer Bahnbrücke: das DGM interpoliert unter dem Deck
#     zwischen den Dammschultern, die Straße darunter ist in Wahrheit eben.
RAIL_HUMP = dict(lon=13.3750, lat=52.5000, height_m=3.0, sigma_m=6.0)


def terrain(lon: np.ndarray, lat: np.ndarray, rng: np.random.Generator | None = None,
            noise_m: float = 0.05) -> np.ndarray:
    east_m = (lon - LON0) * M_PER_DEG_LON
    h = 40.0 + EAST_GRADE * east_m
    in_trench = (lon > TRENCH_LON[0]) & (lon < TRENCH_LON[1])
    h = h - np.where(in_trench, TRENCH_DEPTH, 0.0)
    dx = (lon - PIT["lon"]) * M_PER_DEG_LON
    dy = (lat - PIT["lat"]) * M_PER_DEG_LAT
    h = h - PIT["depth_m"] * np.exp(-(dx ** 2 + dy ** 2) / (2 * PIT["sigma_m"] ** 2))
    in_step_lon = (lon >= STEP["lon"][0]) & (lon <= STEP["lon"][1])
    frac = np.clip((lat - STEP["lat"][0]) / (STEP["lat"][1] - STEP["lat"][0]), 0.0, 1.0)
    h = h + np.where(in_step_lon, STEP["height_m"] * frac, 0.0)
    in_gap = (lon >= GAP["lon"][0]) & (lon <= GAP["lon"][1]) & (lat >= GAP["lat"][0]) & (lat <= GAP["lat"][1])
    h = h - np.where(in_gap, GAP["depth_m"], 0.0)
    in_gap2 = (lon >= GAP2["lon"][0]) & (lon <= GAP2["lon"][1]) & (lat >= GAP2["lat"][0]) & (lat <= GAP2["lat"][1])
    h = h - np.where(in_gap2, GAP2["depth_m"], 0.0)
    in_trough = ((lon >= TROUGH["lon"][0]) & (lon <= TROUGH["lon"][1])
                 & (lat >= TROUGH["lat"][0]) & (lat <= TROUGH["lat"][1]))
    h = h - np.where(in_trough, TROUGH["depth_m"], 0.0)
    dx = (lon - RAIL_HUMP["lon"]) * M_PER_DEG_LON
    dy = (lat - RAIL_HUMP["lat"]) * M_PER_DEG_LAT
    h = h + RAIL_HUMP["height_m"] * np.exp(-(dx * dx + dy * dy) / (2.0 * RAIL_HUMP["sigma_m"] ** 2))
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


def make_pbf_links(path: Path) -> dict[str, int]:
    """PBF für die Kurz-Link-Szenarien (a), (b), (c); gibt Way-IDs nach Rolle zurück."""
    import osmium
    from osmium.osm import mutable

    nodes: list[tuple[int, float, float]] = []
    ways: list[tuple[int, list[int], dict]] = []
    nid = [5000]

    def node(lon, lat):
        nid[0] += 1
        nodes.append((nid[0], lon, lat))
        return nid[0]

    def line(lon, lat0, lat1, step_m=10.0):
        n = max(2, int(abs(lat1 - lat0) * M_PER_DEG_LAT / step_m) + 1)
        return [(lon, float(la)) for la in np.linspace(lat0, lat1, n)]

    # (a) A — kurzer Link L1 (20 m, über der Senke) — B, alles Nord-Süd und eben
    lon = PIT["lon"]
    n1_lat = 52.4790
    n2_lat = n1_lat + 20.0 / M_PER_DEG_LAT
    a = [node(*c) for c in line(lon, 52.4760, n1_lat)]
    n2 = node(lon, n2_lat)
    b = [n2] + [node(*c) for c in line(lon, n2_lat, 52.4820)[1:]]
    ways.append((101, a, {"highway": "residential", "name": "A"}))
    ways.append((102, [a[-1], n2], {"highway": "residential", "name": "L1 kurz über Senke"}))
    ways.append((103, b, {"highway": "residential", "name": "B"}))

    # (b) C (unten) — Rampe R (55 m über die 4-m-Stufe) — D (oben)
    lon = 13.4160
    c = [node(*p) for p in line(lon, 52.4800, 52.4847)]
    d_first = node(lon, 52.4852)
    d = [d_first] + [node(*p) for p in line(lon, 52.4852, 52.4880)[1:]]
    ways.append((111, c, {"highway": "residential", "name": "C unten"}))
    ways.append((112, [c[-1], d_first], {"highway": "residential", "name": "R Rampe"}))
    ways.append((113, d, {"highway": "residential", "name": "D oben"}))

    # (c) T endet 5,6 m vor dem Brückenanfang (nicht verbunden), Brücke über den Graben, dann U
    lon = 13.4175
    t = [node(*p) for p in line(lon, 52.4770, 52.4800)]
    y = node(lon, 52.48005)
    z = node(lon, 52.48070)
    u = [z] + [node(*p) for p in line(lon, 52.48070, 52.4830)[1:]]
    ways.append((121, t, {"highway": "residential", "name": "T vor der Brücke"}))
    ways.append((122, [y, z], {"highway": "residential", "bridge": "yes", "name": "Brücke"}))
    ways.append((123, u, {"highway": "residential", "name": "U nach der Brücke"}))

    # (d) E — Zufahrt P (20 m, Graben ab 3 m) — Brücke — F
    lon = 13.4140
    e = [node(*p) for p in line(lon, 52.4770, 52.4800)]
    p1 = node(lon, 52.4800 + 20.0 / M_PER_DEG_LAT)
    q = node(lon, 52.48080)
    f = [q] + [node(*pt) for pt in line(lon, 52.48080, 52.4830)[1:]]
    ways.append((131, e, {"highway": "primary", "name": "E"}))
    ways.append((132, [e[-1], p1], {"highway": "primary", "name": "P Zufahrt"}))
    ways.append((133, [p1, q], {"highway": "primary", "bridge": "yes", "name": "Brücke 2"}))
    ways.append((134, f, {"highway": "primary", "name": "F"}))

    if path.exists():
        path.unlink()
    with osmium.SimpleWriter(str(path)) as w:
        for i, lo, la in sorted(nodes):
            w.add_node(mutable.Node(id=i, location=(lo, la), version=1))
        for i, refs, tags in ways:
            w.add_way(mutable.Way(id=i, nodes=refs, tags=tags, version=1))
    return {"L1": 102, "ramp": 112, "T": 121, "U": 123, "A": 101, "B": 103, "P": 132, "E": 131, "bridge2": 133}


def make_pbf_uncert(path: Path) -> dict[str, int]:
    """PBF für die Unsicherheit: Way an der Trogwand, gleich langer Vergleichs-Way, langer Way."""
    import osmium
    from osmium.osm import mutable

    nodes: list[tuple[int, float, float]] = []
    ways: list[tuple[int, list[int], dict]] = []
    nid = [9000]

    def node(lon, lat):
        nid[0] += 1
        nodes.append((nid[0], lon, lat))
        return nid[0]

    lat0 = TROUGH["lat"][0] - 10.0 / M_PER_DEG_LAT
    lat1 = TROUGH["lat"][0] + 25.0 / M_PER_DEG_LAT
    lats = np.linspace(lat0, lat1, 5)
    # W: 35 m Nord-Süd, 2 m westlich der Trogwand, die letzten 25 m neben dem Trog
    lon_w = TROUGH["lon"][0] - 2.0 / M_PER_DEG_LON
    ways.append((201, [node(lon_w, float(la)) for la in lats], {"highway": "residential", "name": "an der Trogwand"}))
    # V: gleiche Form 34 m weiter westlich, ebenes Gelände
    lon_v = TROUGH["lon"][0] - 36.0 / M_PER_DEG_LON
    ways.append((202, [node(lon_v, float(la)) for la in lats], {"highway": "residential", "name": "Vergleich"}))
    # L: 1,3 km Ost-West im Norden, weit weg von allem
    lons = np.linspace(13.380, 13.400, 40)
    ways.append((203, [node(float(lo), 52.4950) for lo in lons], {"highway": "secondary", "name": "lang"}))

    if path.exists():
        path.unlink()
    with osmium.SimpleWriter(str(path)) as w:
        for i, lo, la in sorted(nodes):
            w.add_node(mutable.Node(id=i, location=(lo, la), version=1))
        for i, refs, tags in ways:
            w.add_way(mutable.Way(id=i, nodes=refs, tags=tags, version=1))
    return {"wall": 201, "control": 202, "long": 203}


def make_pbf_plausi(path: Path) -> dict[str, int]:
    """
    Short ways that are too steep for their road class, at the trough (e):
    - a 20-m primary_link from the trough floor up through the north wall to the
      ground, between a road on the floor and a road on the ground: even the
      straight line between them is 30 % → no value;
    - a primary road across the whole trough without a bridge tag (missing in
      OSM), between two flat roads on the ground: runs straight between them.
    """
    import osmium
    from osmium.osm import mutable

    nodes: list[tuple[int, float, float]] = []
    ways: list[tuple[int, list[int], dict]] = []
    nid = [15000]

    def node(lon, lat):
        nid[0] += 1
        nodes.append((nid[0], float(lon), float(lat)))
        return nid[0]

    dlat = 1.0 / M_PER_DEG_LAT
    dlon = 1.0 / M_PER_DEG_LON
    lon_mid = 0.5 * (TROUGH["lon"][0] + TROUGH["lon"][1])
    north = TROUGH["lat"][1]
    floor_a, floor_b = node(lon_mid, north - 50 * dlat), node(lon_mid, north - 11 * dlat)
    ground_a, ground_b = node(lon_mid, north + 9 * dlat), node(lon_mid, north + 70 * dlat)
    ways.append((401, [floor_a, node(lon_mid, north - 30 * dlat), floor_b], {"highway": "secondary", "name": "Trogboden"}))
    ways.append((402, [floor_b, node(lon_mid, north - 1 * dlat), ground_a], {"highway": "primary_link", "name": "Rampe"}))
    ways.append((403, [ground_a, node(lon_mid, north + 40 * dlat), ground_b], {"highway": "secondary", "name": "oben"}))
    # primary across the trough at mid latitude, west → east, between flat roads on the ground
    lat_mid = 0.5 * (TROUGH["lat"][0] + TROUGH["lat"][1])
    west, east = TROUGH["lon"][0] - 12 * dlon, TROUGH["lon"][1] + 12 * dlon
    w0, w1 = node(west - 120 * dlon, lat_mid), node(west, lat_mid)
    e0, e1 = node(east, lat_mid), node(east + 120 * dlon, lat_mid)
    ways.append((404, [w0, node(west - 60 * dlon, lat_mid), w1], {"highway": "primary", "name": "West"}))
    ways.append((405, [w1, node(lon_mid, lat_mid), e0], {"highway": "primary", "name": "über dem Trog"}))
    ways.append((406, [e0, node(east + 60 * dlon, lat_mid), e1], {"highway": "primary", "name": "Ost"}))

    if path.exists():
        path.unlink()
    with osmium.SimpleWriter(str(path)) as w:
        for i, lo, la in sorted(nodes):
            w.add_node(mutable.Node(id=i, location=(lo, la), version=1))
        for i, refs, tags in ways:
            w.add_way(mutable.Way(id=i, nodes=refs, tags=tags, version=1))
    return {"floor": 401, "ramp": 402, "ground": 403, "west": 404, "across": 405, "east": 406}


def make_pbf_grid(path: Path, bbox=(13.388, 52.486, 13.402, 52.494), block_m: float = 40.0,
                  node_step_m: float = 15.0, bridge_share: float = 0.03, seed: int = 1) -> int:
    """
    Straßengitter (Nord-Süd und Ost-West alle block_m Meter), in Ways von 1–3
    Blöcken zerlegt; ein Teil davon als Brücke. Gibt die Zahl der Ways zurück.
    """
    import osmium
    from osmium.osm import mutable

    rng = np.random.default_rng(seed)
    lons = np.arange(bbox[0], bbox[2], block_m / M_PER_DEG_LON)
    lats = np.arange(bbox[1], bbox[3], block_m / M_PER_DEG_LAT)
    node_at: dict[tuple[float, float], int] = {}
    nodes: list[tuple[int, float, float]] = []
    ways: list[tuple[int, list[int], dict]] = []
    sub = max(1, int(round(block_m / node_step_m)))
    classes = ["residential", "residential", "tertiary", "secondary", "service"]

    def node(lon, lat):
        key = (round(float(lon), 7), round(float(lat), 7))
        if key not in node_at:
            node_at[key] = 20_000 + len(node_at)
            nodes.append((node_at[key], key[0], key[1]))
        return node_at[key]

    def lines(fixed, axis, along):
        i = 0
        while i < len(axis) - 1:
            j = min(i + int(rng.integers(1, 4)), len(axis) - 1)
            pts = [axis[a] + (axis[a + 1] - axis[a]) * t / sub for a in range(i, j) for t in range(sub)]
            pts.append(axis[j])
            tags = {"highway": classes[int(rng.integers(len(classes)))]}
            if rng.random() < bridge_share:
                tags["bridge"] = "yes"
                tags["layer"] = "1"
            refs = [node(fixed, v) if along == "lat" else node(v, fixed) for v in pts]
            ways.append((2_000_000 + len(ways), refs, tags))
            i = j

    for la in lats:
        lines(la, lons, "lon")
    for lo in lons:
        lines(lo, lats, "lat")

    if path.exists():
        path.unlink()
    with osmium.SimpleWriter(str(path)) as w:
        for i, lo, la in sorted(nodes):
            w.add_node(mutable.Node(id=i, location=(lo, la), version=1))
        for i, refs, tags in ways:
            w.add_way(mutable.Way(id=i, nodes=refs, tags=tags, version=1))
    return len(ways)


def make_pbf_underpass(path: Path) -> dict[str, int]:
    """
    (f) Straße unter einer Bahnbrücke mit Buckel im DGM, in drei Ways geteilt
    (der mittlere liegt unter der Brücke); eine Straße unter einer
    Fußgängerbrücke im ebenen Gelände; eine Straße, die an eine Straßenbrücke
    anschließt (gemeinsamer Knoten, also keine Unterführung).
    """
    import osmium
    from osmium.osm import mutable

    nodes: list[tuple[int, float, float]] = []
    ways: list[tuple[int, list[int], dict]] = []
    nid = [12000]

    def node(lon, lat):
        nid[0] += 1
        nodes.append((nid[0], float(lon), float(lat)))
        return nid[0]

    dlon = 1.0 / M_PER_DEG_LON
    dlat = 1.0 / M_PER_DEG_LAT
    # Die Bahn kreuzt 9 m östlich der Mitte des kurzen Ways: wie in OSM liegt
    # die Teilung selten mittig unter der Brücke
    lon0, lat0 = RAIL_HUMP["lon"] - 9.0 * dlon, RAIL_HUMP["lat"]
    # Straße West-Ost durch den Buckel: -60…-15, -15…+15, +15…+60 m
    xs = [-60, -45, -30, -15, -5, 5, 15, 30, 45, 60]
    ids = {x: node(lon0 + x * dlon, lat0) for x in xs}
    ways.append((301, [ids[x] for x in (-60, -45, -30, -15)], {"highway": "secondary", "name": "West"}))
    ways.append((302, [ids[x] for x in (-15, -5, 5, 15)], {"highway": "secondary", "name": "unter der Bahn"}))
    ways.append((303, [ids[x] for x in (15, 30, 45, 60)], {"highway": "secondary", "name": "Ost"}))
    # Bahnbrücke Nord-Süd, ohne gemeinsamen Knoten
    ways.append((304, [node(RAIL_HUMP["lon"], lat0 + y * dlat) for y in (-30, -10, 10, 30)],
                 {"railway": "rail", "bridge": "yes", "layer": "1"}))
    # Fußgängerbrücke über eine Straße im ebenen Gelände
    lon1 = lon0 + 300 * dlon
    ways.append((305, [node(lon1 + x * dlon, lat0) for x in (-40, -20, 0, 20, 40)], {"highway": "residential", "name": "unter Steg"}))
    ways.append((306, [node(lon1, lat0 + y * dlat) for y in (-15, 0, 15)], {"highway": "footway", "bridge": "yes", "layer": "1"}))
    # Straße endet an einer Straßenbrücke (gemeinsamer Knoten): keine Unterführung
    lon2 = lon0 + 500 * dlon
    shared = node(lon2, lat0)
    ways.append((307, [node(lon2 - 40 * dlon, lat0), node(lon2 - 20 * dlon, lat0), shared], {"highway": "tertiary", "name": "Zufahrt"}))
    ways.append((308, [shared, node(lon2 + 30 * dlon, lat0)], {"highway": "tertiary", "bridge": "yes", "layer": "1"}))

    if path.exists():
        path.unlink()
    with osmium.SimpleWriter(str(path)) as w:
        for i, lo, la in sorted(nodes):
            w.add_node(mutable.Node(id=i, location=(lo, la), version=1))
        for i, refs, tags in ways:
            w.add_way(mutable.Way(id=i, nodes=refs, tags=tags, version=1))
    return {"west": 301, "under": 302, "east": 303, "steg": 305, "zufahrt": 307}


def make_pbf_osm_checks(path: Path) -> dict[str, int]:
    """
    Fälle für die OSM-Prüfung (osm_checks.py):
    - zwei Wohnstraßen kreuzen sich ohne gemeinsamen Knoten (zählt),
    - eine Straße mit layer=1 kreuzt ohne Knoten (zählt nicht), ein Fußweg ebenso,
    - eine 34-m-Brücke vom Gelände hinunter auf den Trogboden (6 m): zu steil,
    - ein Weg auf dem Trogboden endet an der Trogwand, wo ein Weg oben beginnt: Höhensprung.
    """
    import osmium
    from osmium.osm import mutable

    nodes: list[tuple[int, float, float]] = []
    ways: list[tuple[int, list[int], dict]] = []
    nid = [14000]

    def node(lon, lat):
        nid[0] += 1
        nodes.append((nid[0], float(lon), float(lat)))
        return nid[0]

    def line(points):
        return [node(lo, la) for lo, la in points]

    # Kreuzungen
    x1 = line([(13.3990, 52.4800), (13.3995, 52.4800), (13.4000, 52.4800), (13.4005, 52.4800), (13.4010, 52.4800)])
    ways.append((401, x1, {"highway": "residential", "name": "Querstraße A"}))
    ways.append((402, line([(13.40025, 52.4790), (13.40025, 52.4810)]), {"highway": "residential", "name": "Querstraße B"}))
    ways.append((403, line([(13.40075, 52.4790), (13.40075, 52.4810)]), {"highway": "residential", "layer": "1"}))
    ways.append((404, line([(13.39925, 52.4790), (13.39925, 52.4810)]), {"highway": "footway"}))
    # Brücke hinunter in den Trog (Westwand bei lon 13.4185)
    top_w = line([(13.4170, 52.4878), (13.4175, 52.4878), (13.4181, 52.4878)])
    floor_w = line([(13.4186, 52.4878), (13.4190, 52.4878), (13.4194, 52.4878)])
    ways.append((405, top_w, {"highway": "residential", "name": "Oben"}))
    ways.append((406, [top_w[-1], floor_w[0]], {"highway": "residential", "bridge": "yes", "layer": "1"}))
    ways.append((407, floor_w, {"highway": "residential", "name": "Trogboden"}))
    # Höhensprung an der Ostwand (lon 13.4195)
    wall = node(13.4195, 52.4880)
    ways.append((408, [*line([(13.41875, 52.4880), (13.4191, 52.4880)]), wall], {"highway": "residential", "name": "Boden Ost"}))
    ways.append((409, [wall, *line([(13.4197, 52.4880), (13.41995, 52.4880)])], {"highway": "residential", "name": "Oben Ost"}))

    if path.exists():
        path.unlink()
    with osmium.SimpleWriter(str(path)) as w:
        for i, lo, la in sorted(nodes):
            w.add_node(mutable.Node(id=i, location=(lo, la), version=1))
        for i, refs, tags in ways:
            w.add_way(mutable.Way(id=i, nodes=refs, tags=tags, version=1))
    return {"a": 401, "b": 402, "layer1": 403, "footway": 404, "bridge": 406, "floor_east": 408, "top_east": 409}
