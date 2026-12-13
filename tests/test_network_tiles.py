"""
Network variants in tiles (network_smoothing.plan_tiles / solve_tiled): with
enough overlap every way gets practically the same value as in one piece.
"""

import numpy as np
import pytest

from network_smoothing import WayProfile, parse_variant, plan_tiles, solve_network, solve_tiled

STEP = 5.0


def hills(x, y):
    return 50.0 + 12.0 * np.sin(x / 700.0) * np.cos(y / 900.0) + 0.01 * x


def street(nodes, xs, ys, rng, height=hills, noise=0.15):
    """Way through the points (xs, ys) with samples every 5 m; nodes are the OSM ids of its points."""
    seg = np.hypot(np.diff(xs), np.diff(ys))
    cum = np.concatenate(([0.0], np.cumsum(seg)))
    s = np.arange(0.0, cum[-1] + 1e-9, STEP)
    if s[-1] < cum[-1] - 1e-6:
        s = np.append(s, cum[-1])
    x, y = np.interp(s, cum, xs), np.interp(s, cum, ys)
    r = height(x, y) + rng.normal(0.0, noise, s.size)
    conns = [(nid, float(c), float(px), float(py)) for nid, c, px, py in zip(nodes, cum, xs, ys)]
    return WayProfile(length=float(cum[-1]), connectors=conns, s=s, x=x, y=y, r=r, w=np.ones(s.size))


def grid_network(size_m=4000.0, block_m=200.0, seed=3):
    """Streets every block_m in both directions, split into one way per block."""
    rng = np.random.default_rng(seed)
    n = int(size_m / block_m) + 1
    nid = lambda i, j: i * 1000 + j  # noqa: E731
    ways = []
    for i in range(n):
        for j in range(n - 1):
            ways.append(street([nid(i, j), nid(i, j + 1)], np.array([i * block_m] * 2),
                               np.array([j * block_m, (j + 1) * block_m]), rng))
            ways.append(street([nid(j, i), nid(j + 1, i)], np.array([j * block_m, (j + 1) * block_m]),
                               np.array([i * block_m] * 2), rng))
    return ways


def test_every_way_is_counted_in_exactly_one_tile():
    ways = grid_network(size_m=2000.0)
    tiles = plan_tiles(ways, 700.0, 150.0)
    counted = np.zeros(len(ways), dtype=int)
    for members, core in tiles:
        for k, c in zip(members, core):
            counted[k] += c
    assert (counted == 1).all()
    assert len(tiles) == 9  # 2000 m in 700-m tiles: 3 × 3


def test_tiles_give_the_same_slopes_as_one_piece():
    ways = grid_network()
    variants = [parse_variant("netzk80"), parse_variant("netz15_ohne_trend")]
    whole, _ = solve_network(ways, variants)
    tiled = solve_tiled(ways, variants, 1000.0, 400.0)
    for v in variants:
        a = np.array([m["gradient"] for m in whole[v.name]])
        b = np.array([m["gradient"] for m in tiled[v.name]])
        assert np.isfinite(b).all()
        assert np.max(np.abs(a - b)) * 100.0 < 0.01, v.name  # below 0.01 percentage points


def test_long_bridge_keeps_both_connection_heights_across_tiles():
    # 3-km bridge between two roads at 40 and 70 m: both ends belong to other tiles
    rng = np.random.default_rng(1)
    flat = lambda h: (lambda x, y: np.full(np.shape(x), h))  # noqa: E731
    west = street([1, 2], np.array([-500.0, 0.0]), np.array([0.0, 0.0]), rng, flat(40.0), noise=0.0)
    east = street([3, 4], np.array([3000.0, 3500.0]), np.array([0.0, 0.0]), rng, flat(70.0), noise=0.0)
    bridge = WayProfile(length=3000.0, connectors=[(2, 0.0, 0.0, 0.0), (3, 3000.0, 3000.0, 0.0)], structure=True,
                        ends_xy=(0.0, 0.0, 3000.0, 0.0))
    ways = [west, east, bridge]
    v = [parse_variant("netzk80")]
    whole, _ = solve_network(ways, v)
    tiled = solve_tiled(ways, v, 1000.0, 200.0)
    assert whole["netzk80"][2]["net"] * 100 == pytest.approx(1.0, abs=0.01)  # 30 m on 3 km
    assert tiled["netzk80"][2]["net"] * 100 == pytest.approx(1.0, abs=0.01)


def test_trend_variants_match_on_shifted_tiles():
    # Irregular streets on steep terrain: the tiles' bounding boxes do not line up,
    # their trend grids must still sample the same points as one big grid
    def rough(x, y):
        x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
        return 250 + 60 * np.sin(x / 180.0) * np.cos(y / 230.0) + 0.05 * x

    rng = np.random.default_rng(2)
    ways = []
    for i in range(60):
        x0, y0, ang, length = rng.uniform(0, 3000), rng.uniform(0, 3000), rng.uniform(0, np.pi), rng.uniform(150, 600)
        xs = np.array([x0, x0 + length * np.cos(ang)])
        ys = np.array([y0, y0 + length * np.sin(ang)])
        ways.append(street([2 * i, 2 * i + 1], xs, ys, rng, rough, noise=0.1))
    variants = [parse_variant("netz15"), parse_variant("netz30")]
    whole, _ = solve_network(ways, variants, None, rough)
    tiled = solve_tiled(ways, variants, 1000.0, 500.0, rough)
    for v in variants:
        a = np.array([m["gradient"] for m in whole[v.name]])
        b = np.array([m["gradient"] for m in tiled[v.name]])
        assert np.max(np.abs(a - b)) * 100.0 < 0.001, v.name
