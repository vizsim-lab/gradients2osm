"""
End-to-end mit synthetischen Daten: Mapterhorn-Layout (zwei Archive, z13–14),
PBF mit Brücke, dicht gemapptem, flachem und kurzem Way.
"""

import csv
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from tests.synthetic import make_dem_dir, make_pbf

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    dem = make_dem_dir(tmp / "dem", zooms=(13, 14), noise_m=0.05)
    ids = make_pbf(tmp / "test.osm.pbf")
    cmd = [
        sys.executable, str(ROOT / "way_gradients.py"),
        "--pbf", str(tmp / "test.osm.pbf"),
        "--dem", f"mapterhorn:{dem}",
        "--dem-zoom", "14",
        "--target-crs", "EPSG:25833",
        "--out", str(tmp / "out.csv"),
        "--out-parquet", str(tmp / "out.parquet"),
    ]
    subprocess.run(cmd, check=True, cwd=ROOT, capture_output=True, text=True)
    rows = {int(r["osm_id"]): r for r in csv.DictReader(open(tmp / "out.csv", encoding="utf-8"))}
    return tmp, ids, rows


def val(row, col):
    return float(row[col]) if row[col] != "" else None


def test_two_percent_grade_regardless_of_node_density(run):
    _, ids, rows = run
    for role in ("sparse", "dense"):
        r = rows[ids[role]]
        assert val(r, "gradient_wh_pct") == pytest.approx(2.0, abs=0.15)
        assert val(r, "grade_wh_net_pct") == pytest.approx(2.0, abs=0.15)


def test_bridge_is_interpolated_instead_of_zero(run):
    _, ids, rows = run
    r = rows[ids["bridge"]]
    assert r["is_bridge_or_tunnel"] == "1"
    assert val(r, "gradient_smooth_pct") == 0.0  # klassische Spalten wie bisher
    assert val(r, "grade_wh_net_pct") == pytest.approx(2.0, abs=0.3)
    assert rows[ids["sparse"]]["is_bridge_adjacent"] == "1"


def test_endpoint_net_has_sign_like_matsim(run):
    # Höhen nur an den Enden, mit Vorzeichen in Way-Richtung (wie MATSims gradient)
    _, ids, rows = run
    for role in ("sparse", "dense"):
        r = rows[ids[role]]
        assert val(r, "grade_endpoint_net_pct") == pytest.approx(2.0, abs=0.3)
        assert val(r, "grade_endpoint_net_pct") == pytest.approx(val(r, "gradient_endpoint_pct"))
    assert val(rows[ids["bridge"]], "grade_endpoint_net_pct") == 0.0  # klassische Spalten: Bauwerke 0


def test_flat_way_across_archive_boundary(run):
    _, ids, rows = run
    assert val(rows[ids["flat"]], "gradient_wh_pct") < 0.3


def test_short_way_gets_robust_value_but_no_savgol_value(run):
    _, ids, rows = run
    r = rows[ids["short"]]
    assert r["gradient_smooth_pct"] == ""
    assert val(r, "gradient_wh_pct") == pytest.approx(2.0, abs=0.5)


def test_geoparquet_output(run):
    tmp, _, rows = run
    pf = pq.ParquetFile(tmp / "out.parquet")
    geo = json.loads(pf.metadata.metadata[b"geo"])
    assert geo["primary_column"] == "geometry"
    table = pf.read()
    assert table.num_rows == len(rows)
    assert {"gradient_wh_pct", "highway", "tags_json", "geometry"} <= set(table.column_names)


def test_no_negative_zero_loss_on_rising_ways(run):
    # Ways nur bergauf (Gelände steigt nach Osten): Abstieg 0,0, nicht −0,0
    tmp, ids, rows = run
    assert rows[ids["sparse"]]["elevation_loss_m"] == "0.0"
    assert not [r["osm_id"] for r in rows.values() if r["elevation_loss_m"].startswith("-")]
    loss = pq.read_table(tmp / "out.parquet", columns=["elevation_loss_m"]).column(0).to_pylist()
    assert not [v for v in loss if v is not None and math.copysign(1.0, v) < 0]


@pytest.mark.skipif(shutil.which("manby") is None and shutil.which("uv") is None, reason="manby nicht verfügbar")
def test_manby_builds_mlt_pmtiles(run):
    tmp, _, _ = run
    env = {**os.environ, "OUT_DIR": str(tmp / "tiles")}
    subprocess.run(["bash", str(ROOT / "viz/preprocessing/build_pmtiles.sh"), str(tmp / "out.parquet"), "synth"],
                   check=True, cwd=ROOT, env=env, capture_output=True, text=True)
    out = tmp / "tiles" / "synth.mlt.pmtiles"
    assert out.exists() and out.read_bytes()[:7] == b"PMTiles"
    assert out.read_bytes()[99] == 6  # Header-Feld tile_type: 6 = MLT
    from pmtiles.reader import MmapSource, Reader

    with open(out, "rb") as fh:
        meta = Reader(MmapSource(fh)).metadata()
    fields = {k for layer in meta["vector_layers"] for k in layer.get("fields", {})}
    assert {"gradient_wh_pct", "grade_uncert_pct", "osm_id", "highway"} <= fields
    assert not {"tags_json", "uncert_lateral_pct"} & fields
