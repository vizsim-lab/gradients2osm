"""
Glättungs-Varianten (network_smoothing.py) an kleinen, exakt bekannten Netzen.
"""

import numpy as np
import pytest

from network_smoothing import (
    NetworkGraph,
    TrendGrid,
    WayProfile,
    parse_variant,
    per_way_variant,
    profile_metrics,
    valhalla_class_grade,
    valhalla_grade_class,
    valhalla_structure_metrics,
    valhalla_weighted_grade,
)


def straight(x0, y0, x1, y1, height, step=5.0, connectors=()):
    """Gerader Way mit gleichmäßigen Abtastpunkten; height(x, y) liefert die Messwerte."""
    length = float(np.hypot(x1 - x0, y1 - y0))
    n = int(np.ceil(length / step)) + 1
    s = np.linspace(0.0, length, n)
    x = x0 + (x1 - x0) * s / length
    y = y0 + (y1 - y0) * s / length
    conns = []
    for nid, frac in connectors:
        sc = frac * length
        conns.append((nid, sc, x0 + (x1 - x0) * frac, y0 + (y1 - y0) * frac))
    return WayProfile(length=length, connectors=conns, s=s, x=x, y=y, r=height(x, y), w=np.ones(n))


def plane(x, y):
    return 30.0 + 0.04 * x - 0.02 * y


def solve_and_metrics(graph, profiles, ell, trend):
    z, info = graph.solve(ell, trend)
    assert info["converged"]
    return z, [profile_metrics(graph.way_seq[k][1], z[graph.way_seq[k][0]], p.length) for k, p in enumerate(profiles)]


def cross_network(height):
    """Kreuz aus vier Ways um Knoten 1, dazu eine Sackgasse nach Norden."""
    ways = [
        straight(0, 0, 200, 0, height, connectors=[(1, 1.0)]),
        straight(200, 0, 400, 0, height, connectors=[(1, 0.0)]),
        straight(200, 0, 200, 150, height, connectors=[(1, 0.0)]),
        straight(200, -150, 200, 0, height, connectors=[(1, 1.0)]),
    ]
    g = NetworkGraph()
    for w in ways:
        g.add_way(w)
    return g, ways


def test_plane_is_exact_with_trend():
    g, ways = cross_network(plane)
    grid = TrendGrid.build((0, -150, 400, 150), 150.0, plane)
    z, metrics = solve_and_metrics(g, ways, 15.0, grid.at(np.asarray(g.vx), np.asarray(g.vy)))
    assert np.allclose(z, plane(np.asarray(g.vx), np.asarray(g.vy)), atol=1e-6)
    assert metrics[0]["net"] == pytest.approx(0.04, abs=1e-6)
    assert metrics[2]["net"] == pytest.approx(-0.02, abs=1e-6)


def test_without_trend_only_ends_and_junctions_bend():
    # Ohne Trend gilt die Ebene nur abseits von Sackgassen und Kreuzungen: dort
    # klingt eine Abweichung mit exp(−Abstand/ℓ) ab.
    way = straight(0, 0, 600, 0, plane)
    g = NetworkGraph()
    g.add_way(way)
    z, _ = solve_and_metrics(g, [way], 15.0, None)
    vx, vy = np.asarray(g.vx), np.asarray(g.vy)
    mid = (vx > 200) & (vx < 400)
    assert np.allclose(z[mid], plane(vx[mid], vy[mid]), atol=1e-3)
    end = vx < 1
    assert abs(z[end][0] - plane(0.0, 0.0)) > 0.1  # Sackgasse: abgeflacht


def test_junction_has_one_height_and_noise_is_smoothed():
    rng = np.random.default_rng(3)

    def noisy(x, y):
        return 40.0 + rng.normal(0.0, 0.3, np.shape(x))

    g, ways = cross_network(noisy)
    z, metrics = solve_and_metrics(g, ways, 15.0, None)
    node = g.node_vertex[1]
    assert np.isfinite(z[node])
    raw = [abs(per_way_variant(parse_variant("roh"), w, None, None)["gradient"]) for w in ways]
    smooth = [m["gradient"] for m in metrics]
    assert max(smooth) < 0.5 * min(raw)


def test_bridge_is_straight_between_its_ends():
    def valley(x, y):
        return 50.0 - 8.0 * np.exp(-((x - 300.0) / 30.0) ** 2)

    left = straight(0, 0, 250, 0, valley, connectors=[(10, 1.0)])
    right = straight(350, 0, 600, 0, valley, connectors=[(11, 0.0)])
    bridge = WayProfile(length=100.0, connectors=[(10, 0.0, 250.0, 0.0), (11, 100.0, 350.0, 0.0)], structure=True,
                        ends_xy=(250.0, 0.0, 350.0, 0.0))
    g = NetworkGraph()
    for w in (left, right, bridge):
        g.add_way(w)
    z, metrics = solve_and_metrics(g, [left, right, bridge], 15.0, None)
    seq_v, seq_s = g.way_seq[2]
    assert seq_s[0] == 0.0 and seq_s[-1] == pytest.approx(100.0)
    # Gerade: Auf- und Abstieg nur die Differenz der Enden, keine Senke zum Tal
    assert metrics[2]["gain"] + metrics[2]["loss"] < 0.5
    assert abs(z[g.node_vertex[10]] - 50.0) < 0.6


def test_component_without_data_gets_no_value():
    lone = WayProfile(length=50.0, connectors=[], structure=True, ends_xy=(0.0, 0.0, 50.0, 0.0))
    g = NetworkGraph()
    g.add_way(lone)
    z, info = g.solve(15.0, None)
    assert np.isnan(z).all()


def test_grob60_zeroes_short_ways_and_names_parse():
    w = straight(0, 0, 8, 0, plane)
    m = per_way_variant(parse_variant("grob60"), w, None, None)
    assert m["gradient"] == 0.0
    assert parse_variant("valhalla").extern and not parse_variant("grob60").extern
    v = parse_variant("netz15_sigma300")
    assert (v.art, v.ell, v.sigma) == ("netz", 15.0, 300.0)
    assert parse_variant("netz30_ohne_trend").sigma is None
    with pytest.raises(ValueError):
        parse_variant("quatsch")


def dip(x, y):
    """Senke: flacher Boden ±6 m um x = 150, Rampen mit 5 % bis ±60 m (2,7 m tief)."""
    d = np.clip(np.abs(np.asarray(x, dtype=float) - 150.0), 6.0, 60.0)
    return 40.0 + 0.05 * (d - 60.0)


def test_curvature_variant_fills_a_gap_like_the_data_would():
    # Unter einer Brücke (±20 m um den Boden) keine Messwerte. Die Krümmungsvariante
    # setzt die Rampen in die Lücke fort und kommt dem Ergebnis ohne Lücke nahe; die
    # Netzglättung erster Ordnung überbrückt gerade und flacht die Senke ab.
    def run(gap: bool):
        way = straight(0, 0, 300, 0, dip)
        if gap:
            way.w = np.where(np.abs(way.s - 150.0) <= 20.0, 0.0, 1.0)
        g = NetworkGraph()
        g.add_way(way)
        v, sq = g.way_seq[0]
        z1, i1 = g.solve(15.0, None)
        zk, ik = g.solve_curvature(80.0)
        assert i1["converged"] and ik["converged"]
        return {k: profile_metrics(sq, z[v], way.length)["gradient"] for k, z in (("netz", z1), ("netzk", zk))}

    full, gapped = run(False), run(True)
    # Wahrheit: 2 × 2,7 m auf 300 m = 1,8 %. Beide glätten (80 m bzw. ℓ 15 m), die
    # Lücke kostet die Krümmungsvariante aber deutlich weniger
    loss_netz = full["netz"] - gapped["netz"]
    loss_netzk = full["netzk"] - gapped["netzk"]
    assert loss_netzk < 0.7 * loss_netz
    assert gapped["netzk"] > 1.4 * gapped["netz"]


def test_curvature_variant_plane_bridge_and_straight_continuation():
    # Zwei Ways auf einer schiefen Ebene, dazwischen eine Brücke: alles bleibt die Ebene
    a = straight(0, 0, 100, 0, plane, connectors=[(1, 1.0)])
    b = WayProfile(length=60.0, connectors=[(1, 0.0, 100.0, 0.0), (2, 60.0, 160.0, 0.0)], structure=True,
                   ends_xy=(100.0, 0.0, 160.0, 0.0))
    c = straight(160, 0, 300, 0, plane, connectors=[(2, 0.0)])
    g = NetworkGraph()
    for w in (a, b, c):
        g.add_way(w)
    z, info = g.solve_curvature(80.0)
    assert info["converged"]
    assert np.allclose(z, plane(np.asarray(g.vx), np.asarray(g.vy)), atol=1e-3)
    # Tripel nur entlang der Ways, nicht über die Brückenenden
    *_, h1, _ = g.curvature_triplets()
    assert info["triplets"] == h1.size == (len(a.s) - 2) + (len(c.s) - 2)


def crest_bridge(up, down, span, noise=0.0, rng=None, dangling=False):
    """Rampen hinauf zu einer flachen Brücke bei x = 200, die letzten 15 m davor ohne Messwert."""
    def crest(x, y):
        x = np.asarray(x, dtype=float)
        h = np.where(x <= 200, 46 - up * (200 - x), np.where(x >= 200 + span, 46 - down * (x - 200 - span), 46.0))
        return h + (rng.normal(0.0, noise, x.size) if noise else 0.0)

    a = straight(0, 0, 200, 0, crest, connectors=[(1, 1.0)])
    a.w = np.where(a.s >= a.length - 15.0, 0.0, 1.0)
    ways = [a]
    if not dangling:
        c = straight(200 + span, 0, 400 + span, 0, crest, connectors=[(2, 0.0)])
        c.w = np.where(c.s <= 15.0, 0.0, 1.0)
        ways.append(c)
    bridge = WayProfile(length=span, connectors=[(1, 0.0, 200.0, 0.0), (2, span, 200.0 + span, 0.0)],
                        structure=True, ends_xy=(200.0, 0.0, 200.0 + span, 0.0))
    g = NetworkGraph()
    for w in (*ways, bridge):
        g.add_way(w)
    z, info = g.solve_curvature(80.0)
    assert info["converged"]
    v, _ = g.way_seq[len(ways)]
    return g, z, (z[v[-1]] - z[v[0]]) / span * 100.0


def test_curvature_gap_around_a_bridge_is_filled_straight():
    # Die maskierten Meter beider Zufahrten und die Brücke bilden eine Lücke; sie
    # wird gerade zwischen den letzten Messwerten gefüllt, ohne verlängerte Steigung
    g, z, _ = crest_bridge(0.06, 0.02, 20.0)
    gap = g.structure_gaps()
    assert gap.sum() == 8  # je Zufahrt 15 m + Ende: 4 Punkte, darunter die Brückenenden
    x = np.asarray(g.vx)
    lo = np.flatnonzero(~gap & (x < 200))[np.argmax(x[~gap & (x < 200)])]
    hi = np.flatnonzero(~gap & (x > 220))[np.argmin(x[~gap & (x > 220)])]
    chord = z[lo] + (z[hi] - z[lo]) * (x[gap] - x[lo]) / (x[hi] - x[lo])
    assert np.allclose(z[gap], chord, atol=1e-3)
    # keine Krümmungstripel, die einen Punkt der Lücke berühren
    a, b, c, *_ = g.curvature_triplets()
    assert not (gap[a] | gap[b] | gap[c]).any()


def test_curvature_short_noisy_bridges_get_no_invented_slope():
    # Verlängerte man die Steigung der letzten Messwerte über die maskierten 15 m,
    # bekäme eine 8-m-Brücke aus 0,25 m Rauschen leicht 20 % und mehr
    rng = np.random.default_rng(7)
    errors = [abs(crest_bridge(0.03, 0.03, 8.0, noise=0.25, rng=rng)[2]) for _ in range(25)]
    assert max(errors) < 4.0


def test_curvature_dangling_bridge_stays_level():
    # Brücke ohne Anschluss am anderen Ende (Ausschnittsrand): flach statt 6 % weiter
    _, _, pct = crest_bridge(0.06, 0.0, 30.0, dangling=True)
    assert abs(pct) < 0.5


def test_parse_curvature_variant():
    v = parse_variant("netzk80")
    assert v.art == "netzk" and v.ell == 80.0 and "Krümmung" in v.label


def test_curvature_triplets_across_a_straight_junction():
    # Eine Straße, in OSM am Knoten 1 geteilt: über den Knoten läuft der Krümmungsterm weiter
    a = straight(0, 0, 100, 0, plane, connectors=[(1, 1.0)])
    b = straight(100, 0, 200, 0, plane, connectors=[(1, 0.0)])
    side = straight(100, 0, 100, 80, plane, connectors=[(1, 0.0)])  # rechtwinklig: kein Tripel
    g = NetworkGraph()
    for w in (a, b, side):
        g.add_way(w)
    *_, h1, _ = g.curvature_triplets()
    inner = sum(len(w.s) - 2 for w in (a, b, side))
    assert h1.size == inner + 1


# ---------------------------------------------------------------------------
# Valhalla nachgebaut
# ---------------------------------------------------------------------------


def slope(pct):
    return lambda x, y: np.asarray(x, dtype=float) * pct / 100.0


def test_valhalla_divides_short_edges_by_60_m():
    # 30 m mit echten 10 %: Valhalla teilt den Höhenunterschied durch 60 m → 5 %,
    # grob60 (früher „Valhalla-artig“) nimmt die echte Länge
    w = straight(0, 0, 30, 0, slope(10.0))
    m = per_way_variant(parse_variant("valhalla"), w, None, None)
    assert m["net"] == pytest.approx(0.05, abs=1e-9)
    assert m["max"] == pytest.approx(0.05, abs=1e-9)
    assert per_way_variant(parse_variant("grob60"), w, None, None)["net"] == pytest.approx(0.10, abs=1e-6)
    # unter 10 m: Steigung 0
    assert per_way_variant(parse_variant("valhalla"), straight(0, 0, 8, 0, slope(10.0)), None, None)["net"] == 0.0


def test_valhalla_splits_ways_into_edges_at_junctions():
    # 100 m mit 6 %, Kreuzung nach 8 m: die 8-m-Kante zählt mit 0 %, die 92-m-Kante mit 5 %
    whole = per_way_variant(parse_variant("valhalla"), straight(0, 0, 100, 0, slope(6.0)), None, None)
    split = per_way_variant(parse_variant("valhalla"), straight(0, 0, 100, 0, slope(6.0), connectors=((7, 0.08),)),
                            None, None)
    assert whole["net"] == pytest.approx(0.05, abs=1e-9)
    assert split["net"] == pytest.approx(0.92 * 0.05, abs=1e-9)


def test_valhalla_weighted_grade_favours_ascent():
    wg, up, down = valhalla_weighted_grade(np.array([0.0, 6.0, 0.0]))
    # +10 % und −10 %: bergauf wiegt 1 + 10/7, bergab 1 − 10/17
    assert wg == pytest.approx((10 * (1 + 10 / 7) - 10 * (1 - 10 / 17)) / ((1 + 10 / 7) + (1 - 10 / 17)))
    assert (up, down) == pytest.approx((10.0, -10.0))
    assert valhalla_grade_class(wg) == 10


def test_valhalla_uses_masked_samples():
    # 3 m Buckel unter einer Maske (Gewicht 0): grob60 überbrückt ihn, Valhalla sieht ihn
    w = straight(0, 0, 120, 0, lambda x, y: np.where(np.abs(np.asarray(x) - 60.0) < 3.0, 3.0, 0.0))
    w.w[np.abs(w.x - 60.0) < 3.0] = 0.0
    assert per_way_variant(parse_variant("grob60"), w, None, None)["gradient"] == pytest.approx(0.0, abs=1e-9)
    m = per_way_variant(parse_variant("valhalla"), w, None, None)
    assert m["net"] == pytest.approx(valhalla_class_grade(7), abs=1e-9)  # ±5 % auf 60 m, energiegewichtet
    assert m["gain"] == pytest.approx(3.0) and m["loss"] == pytest.approx(3.0)


def test_valhalla_structure_grade_is_capped_at_three_percent():
    m = valhalla_structure_metrics([(0.0, 0.0), (100.0, 10.0)], 100.0)
    assert m["net"] == pytest.approx(valhalla_class_grade(8), abs=1e-9)
    assert m["max"] == pytest.approx(0.03)
    assert m["gain"] == pytest.approx(10.0)
    assert valhalla_structure_metrics([(0.0, 0.0), (100.0, float("nan"))], 100.0) is None
