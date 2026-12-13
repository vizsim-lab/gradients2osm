"""
Netz-Varianten im Ablauf von way_gradients.py (compute_variants): kurze
Brückenzufahrten zählen wie bei Robust nur mit ihren Knoten.
"""

import numpy as np
import pytest
from pyproj import Transformer

from network_smoothing import parse_variant
from way_gradients import WayRecord, compute_variants

CRS = "EPSG:25833"
X0, Y0 = 390_000.0, 5_820_000.0
TO_LONLAT = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True)


class NoDem:
    crs = "EPSG:4326"


def record(osm_id, xs, node_ids, decoupled=False):
    lon, lat = TO_LONLAT.transform(X0 + np.asarray(xs, dtype=float), np.full(len(xs), Y0))
    return WayRecord(osm_id=osm_id, coords=np.column_stack([lon, lat]), node_ids=np.asarray(node_ids, dtype=np.int64),
                     decoupled=decoupled, tags={}, highway="residential")


def stats_for(xs, height, mask=None, approach=False):
    x0, x1 = float(xs[0]), float(xs[-1])
    s = np.arange(0.0, x1 - x0 + 1e-9, 5.0)
    w = np.ones(s.size) if mask is None else np.where(mask(s), 0.0, 1.0)
    profile = {"s": s, "x": X0 + x0 + s, "y": np.full(s.size, Y0), "h": height(s), "w": w}
    node_elev = {i: (0.0, 3.0, float(x - x0)) for i, x in enumerate(xs)}
    out = {"length_m": x1 - x0, "profile": profile, "node_elev": node_elev}
    if approach:
        out["approach"] = True
    return out


def flat(s):
    return np.full(np.shape(s), 40.0)


def test_short_bridge_approach_counts_only_with_its_nodes():
    # Alles liegt eben auf 40 m. Die kurze Zufahrt P zeigt im DGM aber 8 % Gefälle
    # zur Brücke hin (die Senke unter der Brücke, OSM-Brückenende zu kurz). Wie bei
    # Robust soll sie gerade zwischen ihren Nachbarn laufen, ohne Rampe und ohne
    # die Brücke zu kippen.
    a = record(1, [0, 100, 200], [1, 2, 3])
    p = record(2, [200, 230], [3, 4])
    b = record(3, [230, 250], [4, 5], decoupled=True)
    q = record(4, [250, 280], [5, 6])
    c = record(5, [280, 380, 480], [6, 7, 8])
    pending = [
        (a, stats_for([0, 100, 200], flat), False),
        (p, stats_for([200, 230], lambda s: 40.0 - 0.08 * s, mask=lambda s: s >= 15.0, approach=True), True),
        (b, {"length_m": 20.0}, False),
        (q, stats_for([250, 280], flat, mask=lambda s: s <= 15.0, approach=True), True),
        (c, stats_for([280, 380, 480], flat), False),
    ]
    to_metric = Transformer.from_crs("EPSG:4326", CRS, always_xy=True)
    variants = [parse_variant("netzk80"), parse_variant("netz15_ohne_trend")]
    compute_variants(pending, variants, to_metric, NoDem(), CRS, {3, 4, 5, 6}, 15.0, 0.10)
    for v in variants:
        res = {rec.osm_id: stats["variants"][v.name] for rec, stats, _ in pending}
        assert res[2]["gradient"] * 100 == pytest.approx(0.0, abs=0.2), v.name
        assert res[3]["net"] * 100 == pytest.approx(0.0, abs=0.2), v.name
