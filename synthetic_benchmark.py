"""
Synthetisches Testgebiet mit bekannter Wahrheit: Welche Glättung trifft die
echten Steigungen am besten?

Eine Kleinstadt von 2,4 × 2,4 km mit dem, was in echten Daten Ärger macht:

- zwei Hügel (echte Steigungen bis gut 5 %) und eine leichte Neigung des Gebiets,
- ein mäandrierender Fluss im 7 m tiefen Tal mit Brücken; deren Enden liegen in
  OSM bis zu 3 m daneben,
- ein Trog (Unterführung, 6 m tief, senkrechte Wände) mit 6-%-Rampen und
  Brücken darüber,
- ein Damm, auf dem eine Straße 3 m über dem Gelände läuft, und zwei niedrige
  Dämme (1,5 m), auf die querende Straßen mit kurzen echten Rampen hinauffahren,
- Gräben 4,5 m neben einem Teil der Straßen,
- eine Geländestufe mit echten 6-%-Rampen,
- ein Bahndamm (4 m), unter dessen Brücken die Nord-Süd-Straßen hindurchführen,
  jede zweite in einer echten Senke (1,5 m tiefer, Rampen um 5 %); im
  Höhenmodell liegt unter jedem Brückendeck ein Buckel, weil das DGM dort
  zwischen den Dammschultern interpoliert. OSM teilt die Straßen oft genau
  an der Brücke, so entstehen kurze Ways unter dem Deck,
- Fehler im Höhenmodell: kleine Buckel und Mulden (σ 0,4 m, wenige Meter
  groß), wie sie Vegetation oder Objekte im DGM hinterlassen,
- kurze Ways, weil OSM Straßen an Attributwechseln teilt,
- OSM-Geometrie mit räumlich zusammenhängendem Lagefehler (σ ≈ 1,8 m) und
  Zittern einzelner Knoten (0,3 m).

Das Höhenmodell entsteht wie bei Mapterhorn: Pixel als Flächenmittel
(Unterabtastung), 5 cm Rauschen, Rundung je Zoomstufe. Die Wahrheit ist das
Gelände entlang der *richtigen* Mittellinie, auf Brücken die Gerade zwischen
den echten Brückenenden.

    uv run python synthetic_benchmark.py --out output/synthetisch --markdown output/synthetisch.md
"""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from tests.synthetic import (  # noqa: E402
    encode_terrarium_webp,
    lonlat_to_tile,
    mapterhorn_round,
    tile_pixel_lonlat,
    write_archive,
)

LON0, LAT0 = 13.600, 52.400
M_LAT = 111_320.0
M_LON = 111_320.0 * math.cos(math.radians(LAT0))
SIZE = 2400.0
GRID = 100.0
LINES = [50.0 + k * GRID for k in range(24)]  # 50 … 2350

DEFAULT_VARIANTS = "netzk80,netz15,netz30,netz15_ohne_trend,trend25,valhalla,grob60,roh"


def smoothstep(e0: float, e1: float, v):
    t = np.clip((np.asarray(v, dtype=float) - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


# ---------------------------------------------------------------------------
# Gelände
# ---------------------------------------------------------------------------

def river_y(x):
    return 1150.0 + 60.0 * np.sin(np.asarray(x, dtype=float) / 400.0)


# Flusstal: Sohle bis 20 m von der Mitte, steile Ufer bis 30 m; Brücken reichen 32 m weit
RIVER_FLOOR, RIVER_TOP, BRIDGE_HALF = 20.0, 30.0, 32.0
TROUGH_Y, TROUGH_HALF = 450.0, 6.0
DAM_Y = 1850.0
# niedrige Dämme (y, x-Bereich): querende Nord-Süd-Straßen fahren über Rampen hinauf
LOW_DAMS = ((1450.0, 900.0, 1500.0), (2250.0, 900.0, 1500.0))
LOW_DAM_H = 1.5
# Gräben neben jeder dritten Ost-West-Straße
DITCH_OFFSET, DITCH_DEPTH = 4.5, 1.2
# Bahndamm zwischen zwei Ost-West-Straßen; Durchlässe für die Nord-Süd-Straßen
RAIL_Y, RAIL_H, RAIL_CROWN, RAIL_TOE = 1700.0, 4.0, 5.0, 12.0
RAIL_GAP = 6.0  # halbe Breite des Durchlasses zwischen den Widerlagern
RAIL_BRIDGE_HALF = 8.0  # halbe Länge der Bahnbrücke über der Straße
RAIL_DIP = 1.5  # tiefergelegte Durchfahrt, jede zweite Straße


def trough_depth(x):
    x = np.asarray(x, dtype=float)
    return 6.0 * (smoothstep(950, 1050, x) - smoothstep(1350, 1450, x))


def dam_height(x):
    x = np.asarray(x, dtype=float)
    return 3.0 * (smoothstep(1450, 1550, x) - smoothstep(2250, 2350, x))


def low_dam(x, y):
    """Niedrige Dämme samt Rampen der querenden Straßen (echtes Gelände)."""
    h = np.zeros(np.broadcast(x, y).shape)
    for ey, xa, xb in LOW_DAMS:
        along = smoothstep(xa - 30, xa, x) - smoothstep(xb, xb + 30, x)
        body = LOW_DAM_H * along * (1.0 - smoothstep(4.0, 7.0, np.abs(y - ey)))
        ramps = np.zeros_like(h)
        for cx in LINES:
            if xa <= cx <= xb:
                ramp = LOW_DAM_H * (1.0 - smoothstep(4.0, 30.0, np.abs(y - ey)))
                ramps = np.maximum(ramps, ramp * (1.0 - smoothstep(4.0, 7.0, np.abs(x - cx))))
        h = np.maximum(h, np.maximum(body, ramps * along))
    return h


def ditches(x, y):
    """Gräben neben jeder dritten Ost-West-Straße; an Kreuzungen verrohrt (unterbrochen)."""
    x = np.asarray(x, dtype=float)
    h = np.zeros(np.broadcast(x, y).shape)
    # Abstand zur nächsten Nord-Süd-Linie: dort läuft die querende Straße über ein Rohr
    d_line = np.abs(np.mod(x - LINES[0] + GRID / 2.0, GRID) - GRID / 2.0)
    culvert = smoothstep(6.0, 10.0, d_line)
    for k, ly in enumerate(LINES):
        if k % 3 == 1 and ly not in (TROUGH_Y, DAM_Y) and all(ly != d[0] for d in LOW_DAMS):
            d = np.abs(y - ly)
            h = h - DITCH_DEPTH * np.exp(-((d - DITCH_OFFSET) / 0.8) ** 2) * culvert
    return h


def _line_distance(x):
    """Abstand zur nächsten Nord-Süd-Linie und deren Nummer."""
    x = np.asarray(x, dtype=float)
    k = np.rint((x - LINES[0]) / GRID)
    return np.abs(x - (LINES[0] + k * GRID)), k


def rail_gap(x):
    """1 in den Durchlässen unter den Bahnbrücken (senkrechte Widerlager), sonst 0."""
    d, _ = _line_distance(x)
    return 1.0 - smoothstep(RAIL_GAP - 0.5, RAIL_GAP + 0.5, d)


def rail_dip_depth(x):
    """Wie tief die Durchfahrt liegt: jede zweite Straße 1,5 m, sonst ebenerdig."""
    _, k = _line_distance(x)
    return RAIL_DIP * (np.mod(k, 2) == 0)


def railway(x, y):
    """Bahndamm samt Durchlässen und Senken (echtes Gelände)."""
    d = np.abs(np.asarray(y, dtype=float) - RAIL_Y)
    body = RAIL_H * (1.0 - smoothstep(RAIL_CROWN, RAIL_TOE, d))
    gap = rail_gap(x)
    dip = rail_dip_depth(x) * (1.0 - smoothstep(6.0, 36.0, d))
    return body * (1.0 - gap) - dip * gap


def rail_hump(x, y):
    """
    Fehler im Höhenmodell unter dem Brückendeck: keine Bodenpunkte, das DGM
    interpoliert zwischen Dammschultern und Straße – es bleibt ein Buckel von
    halber Durchfahrtshöhe.
    """
    d = np.abs(np.asarray(y, dtype=float) - RAIL_Y)
    deck = 1.0 - smoothstep(3.0, 8.0, d)
    return 0.5 * (RAIL_H + rail_dip_depth(x)) * deck * rail_gap(x)


_ARTIFACTS: dict = {}


def artifacts(x, y):
    """Fehler im Höhenmodell (nicht in der Wahrheit): Buckel und Mulden, σ 0,4 m."""
    if "grid" not in _ARTIFACTS:
        from scipy.ndimage import gaussian_filter

        rng = np.random.default_rng(99)
        n = int(SIZE + 800)
        g = np.zeros((n, n))
        k = int(n * n / 1500)  # etwa ein Objekt je 1.500 m²
        g[rng.integers(0, n, k), rng.integers(0, n, k)] = rng.normal(0.0, 1.0, k)
        g = gaussian_filter(g, 2.0)
        g *= 0.4 / max(g.std(), 1e-9) * 0.35
        _ARTIFACTS["grid"] = g
    g = _ARTIFACTS["grid"]
    xi = np.clip(np.asarray(x, dtype=float) + 400.0, 0, g.shape[1] - 2)
    yi = np.clip(np.asarray(y, dtype=float) + 400.0, 0, g.shape[0] - 2)
    c0, r0 = np.floor(xi).astype(int), np.floor(yi).astype(int)
    dx, dy = xi - c0, yi - r0
    return ((1 - dx) * (1 - dy) * g[r0, c0] + dx * (1 - dy) * g[r0, c0 + 1]
            + (1 - dx) * dy * g[r0 + 1, c0] + dx * dy * g[r0 + 1, c0 + 1])


def dem_surface(x, y):
    """Was das Höhenmodell sieht: Gelände plus Fehler."""
    return terrain(x, y) + artifacts(x, y) + rail_hump(x, y)


def terrain(x, y):
    """Geländehöhe in m (x nach Osten, y nach Norden, Meter ab LON0/LAT0)."""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    h = 35.0 + 0.006 * x
    h = h + 20.0 * np.exp(-((x - 1900.0) ** 2 + (y - 700.0) ** 2) / (2 * 220.0 ** 2))
    h = h + 12.0 * np.exp(-((x - 600.0) ** 2 + (y - 1550.0) ** 2) / (2 * 300.0 ** 2))
    d = np.abs(y - river_y(x))
    h = h - 7.0 * (1.0 - smoothstep(RIVER_FLOOR, RIVER_TOP, d))
    in_trough = np.abs(y - TROUGH_Y) <= TROUGH_HALF
    h = h - np.where(in_trough, trough_depth(x), 0.0)
    h = h + dam_height(x) * (1.0 - smoothstep(4.0, 9.0, np.abs(y - DAM_Y)))
    h = h + 6.0 * smoothstep(1900.0, 2000.0, y) * (1.0 - smoothstep(600.0, 700.0, x))
    h = h + low_dam(x, y) + ditches(x, y) + railway(x, y)
    return h


def to_lonlat(x, y):
    return LON0 + np.asarray(x) / M_LON, LAT0 + np.asarray(y) / M_LAT


def to_xy(lon, lat):
    return (np.asarray(lon) - LON0) * M_LON, (np.asarray(lat) - LAT0) * M_LAT


# ---------------------------------------------------------------------------
# Höhenmodell (Mapterhorn-Layout)
# ---------------------------------------------------------------------------

def write_dem(out_dir: Path, zooms=(13, 14, 15), noise_m: float = 0.05, seed: int = 11) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    lon_min, lat_min = to_lonlat(-200.0, -200.0)
    lon_max, lat_max = to_lonlat(SIZE + 200.0, SIZE + 200.0)
    per_archive: dict[str, dict] = defaultdict(dict)
    for z in zooms:
        x0, y0 = lonlat_to_tile(float(lon_min), float(lat_max), z)
        x1, y1 = lonlat_to_tile(float(lon_max), float(lat_min), z)
        n_sub = 2 if z >= 15 else 3
        dlon = 360.0 / (2 ** z * 512)
        for tx in range(x0, x1 + 1):
            for ty in range(y0, y1 + 1):
                lon, lat = tile_pixel_lonlat(z, tx, ty)
                # Pixel als Flächenmittel: Unterabtastung im Pixel
                dlat = np.gradient(lat, axis=0)
                acc = np.zeros(lon.shape)
                offs = (np.arange(n_sub) + 0.5) / n_sub - 0.5
                for oy in offs:
                    for ox in offs:
                        x, y = to_xy(lon + ox * dlon, lat + oy * dlat)
                        acc += dem_surface(x, y)
                h = acc / (n_sub * n_sub) + rng.normal(0.0, noise_m, size=lon.shape)
                name = f"6-{tx >> (z - 6)}-{ty >> (z - 6)}.pmtiles"
                per_archive[name][(z, tx, ty)] = encode_terrarium_webp(mapterhorn_round(h, z))
    bounds = (float(lon_min), float(lat_min), float(lon_max), float(lat_max))
    for name, tiles in per_archive.items():
        write_archive(out_dir / name, tiles, bounds)
    return out_dir


# ---------------------------------------------------------------------------
# Netz
# ---------------------------------------------------------------------------

@dataclass
class Street:
    """Gerade Straße entlang einer Gitterlinie; t ist die Lage entlang (x bzw. y)."""

    axis: str  # "ns" (t = y, x fest) oder "ew" (t = x, y fest)
    fixed: float
    t0: float
    t1: float
    bridges: list[tuple[float, float]] = field(default_factory=list)  # echte Brückenspannen (t)
    skip_junctions: set[float] = field(default_factory=set)  # Kreuzungen ohne gemeinsamen Knoten
    tags: dict = field(default_factory=dict)

    def xy(self, t):
        t = np.asarray(t, dtype=float)
        if self.axis == "ns":
            return np.full(t.shape, self.fixed), t
        return t, np.full(t.shape, self.fixed)

    def road_height(self, t):
        """Wahre Straßenhöhe: Gelände, auf Brücken die Gerade zwischen den Enden."""
        t = np.asarray(t, dtype=float)
        h = terrain(*self.xy(t))
        for b0, b1 in self.bridges:
            inside = (t > b0) & (t < b1)
            if inside.any():
                h0 = float(terrain(*self.xy(np.array([b0])))[0])
                h1 = float(terrain(*self.xy(np.array([b1])))[0])
                h = np.where(inside, h0 + (h1 - h0) * (t - b0) / (b1 - b0), h)
        return h


def build_streets() -> list[Street]:
    classes = ["residential", "residential", "tertiary", "secondary"]
    streets = []
    for k, x in enumerate(LINES):  # Nord-Süd
        segs = [(LINES[0], LINES[-1])]
        if 1500.0 < x < 2300.0:
            segs = [(LINES[0], DAM_Y - 100.0), (DAM_Y + 100.0, LINES[-1])]  # enden vor dem Damm
        for a, b in segs:
            st = Street("ns", x, a, b, tags={"highway": classes[k % len(classes)]})
            yr = float(river_y(x))
            if a < yr < b:
                st.bridges.append((yr - BRIDGE_HALF, yr + BRIDGE_HALF))
                st.skip_junctions |= {1050.0, 1150.0, 1250.0}
            if 1000.0 < x < 1400.0 and a < TROUGH_Y < b:
                st.bridges.append((TROUGH_Y - 15.0, TROUGH_Y + 15.0))
                st.skip_junctions.add(TROUGH_Y)
            streets.append(st)
    for k, y in enumerate(LINES):  # Ost-West
        if y in (1050.0, 1150.0, 1250.0):
            continue  # im Flusstal
        tags = {"highway": classes[(k + 1) % len(classes)]}
        if y == TROUGH_Y:
            st = Street("ew", y, LINES[0], LINES[-1], tags=dict(tags, highway="secondary"))
            st.skip_junctions |= {1050.0, 1150.0, 1250.0, 1350.0}  # unter den Brücken durch
            streets.append(st)
        elif y == DAM_Y:
            streets.append(Street("ew", y, LINES[0], LINES[-1], tags=dict(tags, highway="secondary")))
        else:
            streets.append(Street("ew", y, LINES[0], LINES[-1], tags=tags))
    return streets


@dataclass
class OsmWay:
    wid: int
    street: Street
    ts: list[float]  # wahre Lage der Knoten entlang der Straße
    bridge: bool
    tags: dict
    underpass: bool = False  # führt unter der Bahnbrücke hindurch
    near_rail: bool = False  # liegt bis 30 m vor oder hinter einer Bahnbrücke


def build_ways(streets: list[Street], rng: np.random.Generator) -> list[OsmWay]:
    """
    Zerlegt die Straßen in OSM-Ways: Knoten alle ~20 m und an Kreuzungen, Ways
    über 1–3 Blöcke, Brücken als eigene Ways mit ungenauen Enden, dazu kurze
    Stücke durch Attributwechsel.
    """
    ways: list[OsmWay] = []
    wid = [3_000_000]
    rail_rng = np.random.default_rng(1700)  # eigener Zufall: der Rest der Stadt bleibt wie zuvor
    for st in streets:
        crossing_ts = [t for t in LINES if st.t0 <= t <= st.t1 and t not in st.skip_junctions]
        # Brückenenden in OSM bis 3 m daneben
        bridge_ts = [(b0 + rng.uniform(-3, 3), b1 + rng.uniform(-3, 3)) for b0, b1 in st.bridges]
        cuts = set(crossing_ts) | {v for b in bridge_ts for v in b}
        under_rail = st.axis == "ns" and st.t0 < RAIL_Y < st.t1
        if under_rail and rail_rng.random() < 0.6:
            # OSM teilt die Straße an der Bahnbrücke (maxheight & Co.): kurzer Way unter dem Deck
            cuts |= {RAIL_Y - rail_rng.uniform(8, 16), RAIL_Y + rail_rng.uniform(8, 16)}
        # zusätzliche Trennstellen: Attributwechsel, manchmal kurz hintereinander
        for a, b in zip(LINES[:-1], LINES[1:]):
            if not (st.t0 <= a and b <= st.t1):
                continue
            u = rng.random()
            if u < 0.15:
                cuts.add(a + rng.uniform(10, GRID - 10))
            elif u < 0.30:
                p = a + rng.uniform(10, GRID - 45)
                cuts |= {p, p + rng.uniform(8, 30)}
        # Abbiegespuren & Co.: kurze Ways direkt an Kreuzungen
        for c in crossing_ts:
            for side in (-1, 1):
                if rng.random() < 0.3:
                    cuts.add(c + side * rng.uniform(12, 25))
        cuts = sorted(c for c in cuts if st.t0 <= c <= st.t1)
        # Stützpunkte alle ~20 m plus Trennstellen
        base = list(np.arange(st.t0, st.t1, 20.0)) + [st.t1]
        skip = {round(v, 3) for v in st.skip_junctions}
        pts = sorted((set(round(v, 3) for v in base) | set(round(c, 3) for c in cuts)) - skip)
        # in Ways teilen: an Brückenenden immer, an Kreuzungen mit 50 %, an Attributwechseln immer
        split_at = {round(v, 3) for b in bridge_ts for v in b}
        split_at |= {round(c, 3) for c in cuts if c not in crossing_ts}
        split_at |= {round(c, 3) for c in crossing_ts if rng.random() < 0.5}
        current = [pts[0]]
        for v in pts[1:]:
            current.append(v)
            if v in split_at or v == pts[-1]:
                mid = 0.5 * (current[0] + current[-1])
                is_bridge = any(b0 < mid < b1 for b0, b1 in bridge_ts)
                tags = dict(st.tags)
                if is_bridge:
                    tags.update(bridge="yes", layer="1")
                if st.axis == "ew" and st.fixed == TROUGH_Y and 950 < mid < 1450:
                    tags["layer"] = "-1"
                lo, hi = min(current[0], current[-1]), max(current[0], current[-1])
                underpass = under_rail and lo < RAIL_Y + RAIL_GAP and hi > RAIL_Y - RAIL_GAP
                near_rail = under_rail and lo < RAIL_Y + 30.0 and hi > RAIL_Y - 30.0
                if underpass and hi - lo < 40:
                    tags["maxheight"] = "3.8"
                wid[0] += 1
                ways.append(OsmWay(wid[0], st, list(current), is_bridge, tags, underpass, near_rail))
                current = [v]
    return ways


def build_railway(rng: np.random.Generator) -> list[tuple[int, list[tuple[float, float]], dict]]:
    """
    Die Bahn auf dem Damm als OSM-Ways: Brücken über jeder Nord-Süd-Straße
    (Enden bis 2 m daneben), dazwischen Dammstücke. Kein gemeinsamer Knoten
    mit den Straßen – genau daran erkennt die Pipeline die Unterführung.
    """
    ways = []
    wid = 4_000_000
    x_prev = 0.0
    for cx in LINES:
        b0 = cx - RAIL_BRIDGE_HALF + rng.uniform(-2, 2)
        b1 = cx + RAIL_BRIDGE_HALF + rng.uniform(-2, 2)
        xs = list(np.arange(x_prev, b0, 20.0)) + [b0]
        wid += 1
        ways.append((wid, [(float(v), RAIL_Y) for v in xs], {"railway": "rail"}))
        wid += 1
        ways.append((wid, [(b0, RAIL_Y), (b1, RAIL_Y)], {"railway": "rail", "bridge": "yes", "layer": "1"}))
        x_prev = b1
    wid += 1
    ways.append((wid, [(float(v), RAIL_Y) for v in list(np.arange(x_prev, SIZE, 20.0)) + [SIZE]], {"railway": "rail"}))
    return ways


def displacement(x, y, rng_params):
    """Räumlich zusammenhängender Lagefehler der OSM-Geometrie (σ ≈ 1,2 m)."""
    dx = np.zeros_like(np.asarray(x, dtype=float))
    dy = np.zeros_like(dx)
    for a, kx, ky, ph, comp in rng_params:
        v = a * np.sin(kx * x + ky * y + ph)
        if comp == 0:
            dx += v
        else:
            dy += v
    return dx, dy


def write_pbf(ways: list[OsmWay], path: Path, rng: np.random.Generator,
              extra: list[tuple[int, list[tuple[float, float]], dict]] = ()) -> None:
    import osmium
    from osmium.osm import mutable

    params = []
    for comp in (0, 1):
        for _ in range(4):
            lam = rng.uniform(300, 900)
            th = rng.uniform(0, 2 * np.pi)
            params.append((rng.normal(0, 1.27), 2 * np.pi * np.cos(th) / lam, 2 * np.pi * np.sin(th) / lam,
                           rng.uniform(0, 2 * np.pi), comp))
    node_id: dict[tuple[float, float], int] = {}
    nodes = []
    way_refs = []
    for w in ways:
        refs = []
        for t in w.ts:
            x, y = w.street.xy(np.array([t]))
            key = (round(float(x[0]), 2), round(float(y[0]), 2))
            if key not in node_id:
                node_id[key] = 50_000 + len(node_id)
                dx, dy = displacement(x, y, params)
                xx = float(x[0] + dx[0] + rng.normal(0, 0.3))
                yy = float(y[0] + dy[0] + rng.normal(0, 0.3))
                lon, lat = to_lonlat(xx, yy)
                nodes.append((node_id[key], float(lon), float(lat)))
            refs.append(node_id[key])
        way_refs.append(refs)
    # weitere Ways (Bahn): eigene Knoten, gleicher Lagefehler
    extra_refs = []
    extra_ids: dict[tuple[float, float], int] = {}
    for _, pts, _ in extra:
        refs = []
        for x, y in pts:
            key = (round(x, 2), round(y, 2))
            if key not in extra_ids:
                extra_ids[key] = 900_000 + len(extra_ids)
                dx, dy = displacement(np.array([x]), np.array([y]), params)
                lon, lat = to_lonlat(x + dx[0] + rng.normal(0, 0.3), y + dy[0] + rng.normal(0, 0.3))
                nodes.append((extra_ids[key], float(lon), float(lat)))
            refs.append(extra_ids[key])
        extra_refs.append(refs)
    if path.exists():
        path.unlink()
    with osmium.SimpleWriter(str(path)) as wr:
        for i, lo, la in sorted(nodes):
            wr.add_node(mutable.Node(id=i, location=(lo, la), version=1))
        for w, refs in zip(ways, way_refs):
            wr.add_way(mutable.Way(id=w.wid, nodes=refs, tags=w.tags, version=1))
        for (wid, _, tags), refs in zip(extra, extra_refs):
            wr.add_way(mutable.Way(id=wid, nodes=refs, tags=tags, version=1))


def truth_table(ways: list[OsmWay]) -> pd.DataFrame:
    rows = []
    for w in ways:
        t0, t1 = w.ts[0], w.ts[-1]
        length = abs(t1 - t0)
        n = max(2, int(math.ceil(length)) + 1)
        t = np.linspace(t0, t1, n)
        h = w.street.road_height(t)
        rows.append({
            "osm_id": w.wid,
            "true_length_m": length,
            "true_gradient_pct": float(np.sum(np.abs(np.diff(h)))) / length * 100.0 if length > 0 else np.nan,
            "true_net_pct": float(h[-1] - h[0]) / length * 100.0 if length > 0 else np.nan,
            "is_bridge_true": w.bridge,
            "is_underpass_true": w.underpass,
            "near_rail_true": w.near_rail,
        })
    return pd.DataFrame(rows).set_index("osm_id")


# ---------------------------------------------------------------------------
# Läufe und Auswertung
# ---------------------------------------------------------------------------

def run_pipeline(pbf: Path, dem: Path, zoom: int, out: Path, extra: list[str], workers: int) -> pd.DataFrame:
    cmd = [sys.executable, str(ROOT / "way_gradients.py"), "--pbf", str(pbf), "--dem", f"mapterhorn:{dem}",
           "--dem-zoom", str(zoom), "--target-crs", "EPSG:25833", "--out", str(out.with_suffix(".csv")),
           "--out-parquet", str(out.with_suffix(".parquet")), "--workers", str(workers), *extra]
    subprocess.run(cmd, check=True, cwd=ROOT, capture_output=True, text=True)
    df = pd.read_parquet(out.with_suffix(".parquet"))
    df = df.drop(columns=[c for c in ("geometry",) if c in df.columns])
    df["osm_id"] = df["osm_id"].astype("int64")
    return df.set_index("osm_id")


@dataclass
class Candidate:
    label: str
    run: str
    gradient_col: str
    net_col: str | None


def candidates(variant_names: list[str]) -> list[Candidate]:
    from network_smoothing import parse_variant

    out = [
        Candidate("Robust heute (Whittaker 80 m + Netzkontext)", "haupt", "gradient_wh_pct", "grade_wh_net_pct"),
        Candidate("Whittaker 80 m ohne Netzkontext", "ohne_netz", "gradient_wh_pct", "grade_wh_net_pct"),
        Candidate("Whittaker 40 m + Netzkontext", "wh40", "gradient_wh_pct", "grade_wh_net_pct"),
        Candidate("Robust heute ohne Unterführungs-Erkennung", "ohne_unterf", "gradient_wh_pct", "grade_wh_net_pct"),
    ]
    for name in variant_names:
        v = parse_variant(name)
        out.append(Candidate(v.label, "haupt", f"{name}_gradient_pct", f"{name}_net_pct"))
    out.append(Candidate("Savitzky-Golay (alt, „Geglättet“)", "haupt", "gradient_smooth_pct", None))
    # Höhen nur an den Enden, wie MATSim main aus den Höhen der Linkknoten
    out.append(Candidate("Endpunkt (wie MATSim heute)", "haupt", "gradient_endpoint_pct", "grade_endpoint_net_pct"))
    return out


# HBEFA-Steigungsklassen 0, ±2, ±4, ±6 % mit Grenzen bei 1, 3 und 5 % (Leitfaden Verkehrssituationen)
HBEFA_BOUNDS_PCT = (1.0, 3.0, 5.0)


def hbefa_class(net_pct) -> np.ndarray:
    """Klasse mit Vorzeichen in Way-Richtung: −6, −4, −2, 0, 2, 4, 6 (NaN bleibt NaN)."""
    v = np.asarray(net_pct, dtype=float)
    a = np.abs(v)
    lo, mid, hi = HBEFA_BOUNDS_PCT
    cls = np.select([a < lo, a < mid, a < hi], [0.0, 2.0, 4.0], 6.0)
    return np.where(np.isfinite(v), np.sign(v) * cls, np.nan)


def evaluate(runs: dict[str, pd.DataFrame], truth: pd.DataFrame, cands: list[Candidate], min_len: float = 15.0) -> pd.DataFrame:
    """
    Fehler je Verfahren, getrennt nach dem, worauf es ankommt:
    - flach (wahr < 1 %): Scheinsteigung, p95 der Schätzung,
    - steil (wahr ≥ 4 %): wie viel der echten Steigung erhalten bleibt (Median Schätzung/Wahrheit),
    - kurze Ways (< 40 m) getrennt, Brücken, Netto-Steigung mit Vorzeichen (MATSims gradient).
    """
    ref = truth[truth["true_length_m"] >= min_len]
    rows = []
    for c in cands:
        df = runs[c.run]
        j = ref.join(df[[col for col in (c.gradient_col, c.net_col) if col]], how="left")
        est = j[c.gradient_col]
        tru = j["true_gradient_pct"]
        has = est.notna()
        aerr = (est - tru)[has].abs()
        short = j["true_length_m"] < 40.0
        flat = has & (tru < 1.0) & ~j["is_bridge_true"]
        steep = has & (tru >= 4.0) & ~j["is_bridge_true"]
        br = has & j["is_bridge_true"]
        up = has & j["near_rail_true"]

        def q(series, p):
            return series.quantile(p) if len(series) else np.nan

        row = {
            "Verfahren": c.label,
            "Abdeckung": has.mean() * 100.0,
            "Fehler Median": aerr.median(),
            "Fehler p95": q(aerr, 0.95),
            "flach p95": q(est[flat & ~short], 0.95),
            "flach kurz p95": q(est[flat & short], 0.95),
            "Scheinsteil": int(((tru <= 3.0) & (est >= 6.0)).sum()),
            "steil erhalten": (est[steep & ~short] / tru[steep & ~short]).median() * 100.0 if (steep & ~short).any() else np.nan,
            "steil kurz erhalten": (est[steep & short] / tru[steep & short]).median() * 100.0 if (steep & short).any() else np.nan,
            "Brücken Median": (est[br] - tru[br]).abs().median() if br.any() else np.nan,
            "an Bahnbrücken p95": q((est[up] - tru[up]).abs(), 0.95),
        }
        if c.net_col:
            net = j[c.net_col]
            hn = net.notna()
            nerr = (net - j["true_net_pct"])[hn].abs()
            row["Netto Median"] = nerr.median()
            row["Netto p95"] = q(nerr, 0.95)
            # Klassentreffer: Längenanteil mit derselben HBEFA-Klasse wie die Wahrheit
            lw = j.loc[hn, "true_length_m"]
            hit = hbefa_class(net[hn]) == hbefa_class(j.loc[hn, "true_net_pct"])
            row["HBEFA-Klasse"] = float((lw * hit).sum() / lw.sum() * 100.0) if lw.sum() > 0 else np.nan
        else:
            row["Netto Median"] = row["Netto p95"] = row["HBEFA-Klasse"] = np.nan
        rows.append(row)
    return pd.DataFrame(rows)


COLUMNS = [
    ("Verfahren", "{}"),
    ("Fehler Median", "{:.2f}"),
    ("Fehler p95", "{:.2f}"),
    ("flach p95", "{:.2f}"),
    ("flach kurz p95", "{:.2f}"),
    ("Scheinsteil", "{}"),
    ("steil erhalten", "{:.0f} %"),
    ("steil kurz erhalten", "{:.0f} %"),
    ("Brücken Median", "{:.2f}"),
    ("an Bahnbrücken p95", "{:.2f}"),
    ("Netto Median", "{:.2f}"),
    ("Netto p95", "{:.2f}"),
    ("HBEFA-Klasse", "{:.1f} %"),
    ("Abdeckung", "{:.0f} %"),
]


def fmt_cell(value, pattern: str) -> str:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return "–"
    return pattern.format(value)


def to_markdown(results: dict[int, pd.DataFrame], truth: pd.DataFrame, uncert_check: dict[int, tuple]) -> str:
    ref = truth[truth["true_length_m"] >= 15]
    out = ["## Synthetisches Testgebiet (bekannte Wahrheit)\n",
           f"{len(ref):,} Ways ab 15 m, davon {int(ref['is_bridge_true'].sum())} Brücken, "
           f"{int(ref['is_underpass_true'].sum())} unter der Bahn hindurch "
           f"({int(ref['near_rail_true'].sum())} bis 30 m davor oder dahinter), "
           f"{int((ref['true_length_m'] < 40).sum())} kürzer als 40 m, {int((ref['true_gradient_pct'] < 1).sum())} "
           f"wirklich flach (< 1 %) und {int((ref['true_gradient_pct'] >= 4).sum())} wirklich steil (≥ 4 %).\n",
           "Werte in Prozentpunkten (pp) bzw. Prozent:\n",
           "- **Fehler:** Betrag der Abweichung der mittleren |Steigung| von der Wahrheit.",
           "- **flach p95:** 95-%-Wert der *geschätzten* Steigung auf wirklich flachen Ways (ab 40 m bzw. kurz), also Scheinsteigung. Kleiner ist besser.",
           "- **Scheinsteil:** wahr ≤ 3 %, geschätzt ≥ 6 %.",
           "- **steil erhalten:** Schätzung / Wahrheit auf wirklich steilen Ways (Median). 100 % ist ideal, darunter wird abgeflacht.",
           "- **an Bahnbrücken p95:** Fehler auf Ways bis 30 m vor oder hinter den Bahnbrücken (Buckel im Höhenmodell unter dem Deck, teils echte Senken).",
           "- **Netto:** Fehler der Steigung mit Vorzeichen von Ende zu Ende, wie MATSims `gradient`.",
           "- **HBEFA-Klasse:** Längenanteil der Ways, deren Netto-Steigung in derselben HBEFA-Klasse liegt "
           "wie die wahre (0, ±2, ±4, ±6 %, Grenzen bei 1, 3 und 5 %). Damit rechnen Emissionsmodelle.\n"]
    for zoom, df in results.items():
        out.append(f"### Zoom {zoom}\n")
        out.append("| " + " | ".join(c for c, _ in COLUMNS) + " |")
        out.append("|---|" + "---|" * (len(COLUMNS) - 1))
        for _, r in df.sort_values("Fehler p95").iterrows():
            out.append("| " + " | ".join(fmt_cell(r[c], f) for c, f in COLUMNS) + " |")
        out.append("")
        if zoom in uncert_check:
            hi, lo, n_hi = uncert_check[zoom]
            out.append(f"Unsicherheit (Hauptvariante): {n_hi} Ways mit ± ≥ 2 %; deren Fehler p95 "
                       f"{fmt_cell(hi, '{:.2f}')} pp, bei den übrigen {fmt_cell(lo, '{:.2f}')} pp.\n")
    return "\n".join(out)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, default=ROOT / "output" / "synthetisch")
    p.add_argument("--zooms", default="13,14,15")
    p.add_argument("--varianten", default=DEFAULT_VARIANTS)
    p.add_argument("--workers", type=int, default=0)
    p.add_argument("--seed", type=int, default=5)
    p.add_argument("--markdown", type=Path, default=None)
    args = p.parse_args()

    # absolut: way_gradients.py löst relative Eingaben gegen input/ auf
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    zooms = [int(z) for z in args.zooms.split(",") if z.strip()]
    rng = np.random.default_rng(args.seed)
    dem = write_dem(out / "dem", zooms=tuple(zooms))
    streets = build_streets()
    ways = build_ways(streets, rng)
    pbf = out / "stadt.osm.pbf"
    write_pbf(ways, pbf, rng, extra=build_railway(np.random.default_rng(args.seed + 1)))
    truth = truth_table(ways)
    names = [v for v in args.varianten.split(",") if v.strip()]
    cands = candidates(names)
    results = {}
    uncert_check = {}
    for z in zooms:
        runs = {
            "haupt": run_pipeline(pbf, dem, z, out / f"z{z}", ["--varianten", ",".join(names)], args.workers),
            "ohne_netz": run_pipeline(pbf, dem, z, out / f"z{z}_ohne_netz",
                                      ["--wh-anchor-max-len-m", "0", "--wh-approach-max-len-m", "0",
                                       "--wh-approach-layer-max-len-m", "0"], args.workers),
            "wh40": run_pipeline(pbf, dem, z, out / f"z{z}_wh40", ["--wh-cutoff-m", "40"], args.workers),
            "ohne_unterf": run_pipeline(pbf, dem, z, out / f"z{z}_ohne_unterf", ["--unterfuehrungen", "aus"], args.workers),
        }
        results[z] = evaluate(runs, truth, cands)
        h = runs["haupt"].join(truth, how="inner")
        h = h[(h["true_length_m"] >= 15) & h["gradient_wh_pct"].notna() & h["grade_uncert_pct"].notna()]
        e = (h["gradient_wh_pct"] - h["true_gradient_pct"]).abs()
        hi = h["grade_uncert_pct"] >= 2.0
        uncert_check[z] = (e[hi].quantile(0.95) if hi.any() else float("nan"), e[~hi].quantile(0.95), int(hi.sum()))
    report = to_markdown(results, truth, uncert_check)
    print(report)
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()
