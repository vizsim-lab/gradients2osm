"""
Unterführungen (underpasses.py): Straßen unter Brücken.

(f) Unter einer Bahnbrücke zeigt das DGM einen 3-m-Buckel (Interpolation
    zwischen den Dammschultern), die Straße ist in Wahrheit eben. Erkannt wird
    die Unterführung, weil die Bahnbrücke die Straße kreuzt, ohne einen Knoten
    mit ihr zu teilen. Mit Erkennung fällt der Buckel aus dem Profil.
"""

import csv
import subprocess
import sys
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest

from tests.synthetic import make_dem_dir, make_pbf_underpass
from profile_smoothing import WhParams
from underpasses import Structure, find_underpasses
from way_gradients import WayTask, classify_way

ROOT = Path(__file__).resolve().parents[1]


def run(tmp: Path, dem: Path, pbf: Path, name: str, *extra: str) -> tuple[dict[int, dict], Path]:
    out = tmp / f"{name}.csv"
    pq_out = tmp / f"{name}.parquet"
    subprocess.run(
        [sys.executable, str(ROOT / "way_gradients.py"), "--pbf", str(pbf), "--dem", f"mapterhorn:{dem}",
         "--dem-zoom", "14", "--target-crs", "EPSG:25833", "--out", str(out), "--out-parquet", str(pq_out),
         "--rohprofil-bis-m", "60", *extra],
        check=True, cwd=ROOT, capture_output=True, text=True,
    )
    return {int(r["osm_id"]): r for r in csv.DictReader(open(out, encoding="utf-8"))}, pq_out


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("underpass")
    dem = make_dem_dir(tmp / "dem", zooms=(14,), noise_m=0.03)
    pbf = tmp / "underpass.osm.pbf"
    ids = make_pbf_underpass(pbf)
    return ids, {
        "an": run(tmp, dem, pbf, "an"),
        "aus": run(tmp, dem, pbf, "aus", "--unterfuehrungen", "aus"),
        "varianten": run(tmp, dem, pbf, "varianten", "--varianten", "netzk80,netz15_ohne_trend"),
    }


def test_way_under_railway_bridge_is_detected(results):
    ids, res = results
    rows, _ = res["an"]
    assert rows[ids["under"]]["underpass_kind"] == "Bahn"
    assert float(rows[ids["under"]]["underpass_m"]) >= 15.0  # Kreuzung 9 m neben der Mitte des 30-m-Ways
    assert rows[ids["steg"]]["underpass_kind"] == "Weg"
    # angeschlossene Straßenbrücke ist keine Unterführung
    assert rows[ids["zufahrt"]]["underpass_kind"] == ""


def test_hump_under_the_bridge_no_longer_makes_a_steep_way(results):
    # Das Gelände steigt überall gleichmäßig um 2 % nach Osten an.
    ids, res = results
    on, _ = res["an"]
    off, _ = res["aus"]
    assert float(off[ids["under"]]["gradient_wh_pct"]) > 5.0, "ohne Erkennung bleibt der Buckel im Profil"
    for key in ("west", "under", "east"):
        assert float(on[ids[key]]["gradient_wh_pct"]) == pytest.approx(2.0, abs=0.5), key


def test_raw_profile_marks_masked_samples(results):
    ids, res = results
    _, pq_path = res["an"]
    t = pq.read_table(pq_path, columns=["osm_id", "rohprofil", "underpass_kind"]).to_pydict()
    prof = dict(zip(t["osm_id"], t["rohprofil"]))[ids["under"]]
    assert "[" in prof  # unter der Brücke: nicht verwendet
    heights = [float(v.strip("[]")) for v in prof.split()]
    assert max(heights) - min(heights) > 2.0  # der Buckel steckt in den Rohdaten


def test_find_underpasses_geometry():
    road = np.array([[0.0, 0.0], [100.0, 0.0]])
    rail = np.array([[50.0, -30.0], [50.0, 30.0]])
    diag = np.array([[20.0, -30.0], [80.0, 30.0]])  # 45° schräg
    st = [Structure(1, "Bahn", rail, np.array([10, 11])), Structure(2, "Weg", diag, np.array([12, 13]))]
    out = find_underpasses([road], [np.array([1, 2])], st, [rail, diag], buffer_m=5.0)
    u = out[0]
    assert u.kind == "Bahn"
    (a, b), = u.intervals  # Bahn ±12 m und schräger Steg ±(2,5/sin45°+5) überlappen bei x=50
    assert a == pytest.approx(50 - 12, abs=0.5) and b == pytest.approx(50 + 12, abs=0.5)
    # gemeinsamer Knoten: keine Unterführung
    st_conn = [Structure(3, "Straße", rail, np.array([2, 99]))]
    assert find_underpasses([road], [np.array([1, 2])], st_conn, [rail]) == {}


def test_find_underpasses_ignores_bridge_ends_and_upper_layers():
    road = np.array([[0.0, 0.0], [100.0, 0.0]])
    nodes = [np.array([1, 2])]
    # Steg endet frei auf der Straße (kein gemeinsamer Knoten): keine Unterführung
    landing = np.array([[50.0, 20.0], [50.0, 0.0]])
    assert find_underpasses([road], nodes, [Structure(1, "Weg", landing, np.array([10, 11]))], [landing]) == {}
    # Viadukt genau über der Straße geteilt: beide Teile enden dort, das zählt
    north = np.array([[50.0, 30.0], [50.0, 0.0]])
    south = np.array([[50.0, 0.0], [50.0, -30.0]])
    st = [Structure(2, "Bahn", north, np.array([20, 21])), Structure(3, "Bahn", south, np.array([21, 22]))]
    assert find_underpasses([road], nodes, st, [north, south])[0].kind == "Bahn"
    # Straße liegt höher als die Brücke (layer 2 über layer 1): keine Unterführung
    rail = np.array([[50.0, -30.0], [50.0, 30.0]])
    st = [Structure(4, "Bahn", rail, np.array([30, 31]), layer=1)]
    assert find_underpasses([road], nodes, st, [rail], road_layers=[2]) == {}
    assert find_underpasses([road], nodes, st, [rail], road_layers=[0])[0].kind == "Bahn"


def test_mostly_covered_way_is_interpolated_like_an_approach():
    # 25 m, davon 18 m unter der Brücke: das Rest-Profil trägt nicht
    task = WayTask(coords=np.zeros((2, 2)), layer=0, drop_first=False, drop_last=False, mask_first=0.0,
                   mask_last=0.0, query_idx=[], under=((7.0, 30.0),))
    stats = {"length_m": 25.0, "wh": {"gradient_wh": 0.1}, "wh_raw": {"w": np.ones(6)}}
    assert classify_way(stats, task, WhParams())[0] == "approach"
    # 100 m, davon 18 m unter der Brücke: eigenes Profil
    task.under = ((40.0, 58.0),)
    stats["length_m"] = 100.0
    assert classify_way(stats, task, WhParams())[0] != "approach"


def test_network_variants_interpolate_the_way_under_the_bridge(results):
    # Wie Robust: Der Way unter der Bahnbrücke zählt nur mit seinen Knoten, also
    # gerade zwischen den Nachbarn. Sein Rest-Profil an den Dammschultern würde
    # sonst bei „Netz mit Krümmung“ als Rampe fortgesetzt. Wahr sind überall 2 %.
    ids, runs = results
    rows, _ = runs["varianten"]
    for key in ("west", "under", "east"):
        for col in ("gradient_wh_pct", "netzk80_gradient_pct", "netz15_ohne_trend_gradient_pct"):
            assert float(rows[ids[key]][col]) == pytest.approx(2.0, abs=0.7), (key, col, rows[ids[key]][col])


def test_masked_intervals_for_the_viz(results):
    from way_gradients import masked_intervals

    assert masked_intervals(np.arange(0, 30, 5.0), np.array([1, 0, 0, 1, 1, 0]), 5.0, 25.0) == "2.5-12.5;22.5-25.0"
    assert masked_intervals(np.arange(0, 10, 5.0), np.ones(2), 5.0, 5.0) is None
    ids, res = results
    _, pq_path = res["an"]
    t = pq.read_table(pq_path, columns=["osm_id", "dem_masked_iv"]).to_pydict()
    iv = dict(zip(t["osm_id"], t["dem_masked_iv"]))
    assert iv[ids["under"]] and iv[ids["west"]] is None
