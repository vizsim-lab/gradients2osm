"""
Parallel rechnen: Mit zwei Worker-Prozessen muss exakt dasselbe herauskommen
wie mit einem Prozess – CSV bytegleich, GeoParquet als gleiche Tabelle. Das
Gitter quert den Graben und enthält Brücken, damit Netzkontext, Zufahrten und
Brücken-Interpolation mitlaufen.
"""

import subprocess
import sys
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from tests.synthetic import make_dem_dir, make_pbf_grid

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("parallel")
    dem = make_dem_dir(tmp / "dem", zooms=(14,), noise_m=0.05)
    pbf = tmp / "grid.osm.pbf"
    n_ways = make_pbf_grid(pbf, block_m=25.0)
    out = {}
    for workers in (1, 2):
        csv_path = tmp / f"w{workers}.csv"
        pq_path = tmp / f"w{workers}.parquet"
        # network variants in small tiles, so the workers get several tiles each
        proc = subprocess.run(
            [sys.executable, str(ROOT / "way_gradients.py"), "--pbf", str(pbf), "--dem", f"mapterhorn:{dem}",
             "--dem-zoom", "14", "--target-crs", "EPSG:25833", "--out", str(csv_path),
             "--out-parquet", str(pq_path), "--workers", str(workers),
             "--varianten", "netzk80,netz15_ohne_trend", "--network-tile-km", "0.3", "--network-overlap-m", "150",
             *(["--network-tile-check"] if workers == 2 else [])],
            check=True, cwd=ROOT, capture_output=True, text=True,
        )
        out[workers] = (csv_path, pq_path, proc.stderr)
    return n_ways, out


def test_grid_is_big_enough_to_be_split(runs):
    n_ways, out = runs
    assert n_ways > 1000
    assert "Rechne mit 2 Prozessen" in out[2][2]
    assert "Brücken/Tunnel/überdeckt" in out[2][2]


def test_two_workers_give_identical_csv(runs):
    _, out = runs
    assert out[1][0].read_bytes() == out[2][0].read_bytes()


def test_two_workers_give_identical_geoparquet(runs):
    _, out = runs
    a = pq.read_table(out[1][1])
    b = pq.read_table(out[2][1])
    assert a.num_rows == b.num_rows
    assert a.equals(b)


def test_tiles_match_one_piece(runs):
    _, out = runs
    log = out[2][2]
    assert "Kacheln zu 0.3 km" in log
    # the tile check solved in one piece too: tiles differ by less than 0.1 pp everywhere
    for name in ("netzk80", "netz15_ohne_trend"):
        line = next(l for l in log.splitlines() if f"Kacheln gegen ein Stück, {name}:" in l)
        assert "über 0,1 pp: 0;" in line and "nur in einem der beiden ohne Wert: 0" in line, line
