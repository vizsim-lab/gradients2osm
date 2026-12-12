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
        proc = subprocess.run(
            [sys.executable, str(ROOT / "way_gradients.py"), "--pbf", str(pbf), "--dem", f"mapterhorn:{dem}",
             "--dem-zoom", "14", "--target-crs", "EPSG:25833", "--out", str(csv_path),
             "--out-parquet", str(pq_path), "--workers", str(workers)],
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
