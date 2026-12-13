"""
OSM-Prüfung (osm_checks.py, way_gradients.py --diagnose-json) und die
Analyse-Datei für die Viz (analysis_export.py).
"""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from osm_checks import find_unconnected_crossings, height_jumps
from tests.synthetic import make_dem_dir, make_pbf_osm_checks

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("checks")
    dem = make_dem_dir(tmp / "dem", zooms=(14,), noise_m=0.03)
    pbf = tmp / "checks.osm.pbf"
    ids = make_pbf_osm_checks(pbf)
    diag = tmp / "diagnose.json"
    pq_out = tmp / "out.parquet"
    subprocess.run(
        [sys.executable, str(ROOT / "way_gradients.py"), "--pbf", str(pbf), "--dem", f"mapterhorn:{dem}",
         "--dem-zoom", "14", "--target-crs", "EPSG:25833", "--out", str(tmp / "out.csv"),
         "--out-parquet", str(pq_out), "--diagnose-json", str(diag)],
        check=True, cwd=ROOT, capture_output=True, text=True,
    )
    return ids, json.loads(diag.read_text()), pq_out, diag, tmp


def test_crossings_without_node_and_without_structure(run):
    ids, d, *_ = run
    by_pair = {frozenset((c["a"], c["b"])): c for c in d["kreuzungen"]}
    same = by_pair[frozenset((ids["a"], ids["b"]))]
    assert same["layer"] == same["layer_b"] == 0
    # layer=1 ohne bridge-Tag über einer Straße: fehlendes Bauwerk-Tag
    other = by_pair[frozenset((ids["a"], ids["layer1"]))]
    assert {other["layer"], other["layer_b"]} == {0, 1}
    assert not any(ids["footway"] in p for p in by_pair)


def test_steep_bridge_and_height_jump(run):
    ids, d, *_ = run
    steep = {b["way"]: b for b in d["bauwerke_zu_steil"]}
    assert ids["bridge"] in steep and abs(steep[ids["bridge"]]["net_pct"]) > 10
    jumps = [j for j in d["hoehenspruenge"] if {j["way_tief"], j["way_hoch"]} == {ids["floor_east"], ids["top_east"]}]
    assert jumps and jumps[0]["jump_m"] >= 1.0
    assert jumps[0]["way_tief"] == ids["floor_east"]


def test_analysis_export(run):
    ids, _, pq_out, diag, tmp = run
    out = tmp / "x.analyse.json"
    subprocess.run([sys.executable, str(ROOT / "analysis_export.py"), "--parquet", str(pq_out), "--diagnose", str(diag),
                    "--out", str(out), "--markdown", str(tmp / "p.md")], check=True, cwd=ROOT, capture_output=True)
    doc = json.loads(out.read_text())
    fields = doc["felder"]
    assert fields[0] == "osm_id" and fields[-1] == "bbox" and "gradient_wh_pct" in fields
    assert all(len(w) == len(fields) for w in doc["wege"])
    assert len(doc["pruefung"]["kreuzungen"]) >= 1
    md = (tmp / "p.md").read_text()
    assert "Kreuzungen ohne gemeinsamen Knoten" in md


def test_unit_crossings_and_jumps():
    a = np.array([[0.0, 0.0], [100.0, 0.0]])
    b = np.array([[50.0, -50.0], [50.0, 50.0]])
    out = find_unconnected_crossings([a, b], [np.array([1, 2]), np.array([3, 4])], [0, 0], ["residential", "tertiary"])
    assert len(out) == 1 and out[0][:2] == (0, 1) and out[0][2] == pytest.approx(50.0)
    # gemeinsamer Knoten: nichts; Fußweg: nicht geprüft
    assert find_unconnected_crossings([a, b], [np.array([1, 2]), np.array([2, 4])], [0, 0], ["residential"] * 2) == []
    assert find_unconnected_crossings([a, b], [np.array([1, 2]), np.array([3, 4])], [0, 0], ["residential", "footway"]) == []
    jumps = height_jumps({7: (40.0, 11), 8: (40.0, 12)}, {7: (42.5, 13), 8: (40.5, 14)}, {7: 2, 8: 2})
    assert jumps == [(7, 2.5, 11, 13, 2)]
