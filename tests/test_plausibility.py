"""
Short ways steeper than plausible for their road class, or very uncertain
next to a bridge, run straight between their neighbours like bridge
approaches; if even that is too steep, they get no value.
"""

import csv
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from profile_smoothing import WhParams, class_max_grade, parse_class_max_grade
from tests.synthetic import make_dem_dir, make_pbf_plausi
from way_gradients import WayTask, approach_choice, classify_way

ROOT = Path(__file__).resolve().parents[1]


def task(highway="primary", adjacent=False, layer=0):
    return WayTask(coords=np.zeros((2, 2)), layer=layer, drop_first=adjacent, drop_last=False, mask_first=0.0,
                   mask_last=0.0, query_idx=[], highway=highway)


def stats(length, grade, uncert=0.005):
    return {"length_m": length, "wh": {"gradient_wh": grade, "grade_wh_net": grade},
            "wh_raw": {"w": np.ones(3)}, "uncert": {"grade_uncert": uncert}}


def test_class_limits_and_parsing():
    wh = WhParams()
    assert class_max_grade(wh, "primary") == 0.12
    assert class_max_grade(wh, "motorway_link") == 0.08  # links use their base class
    assert class_max_grade(wh, "residential") is None
    assert parse_class_max_grade("motorway=8, primary=12.5") == (("motorway", 0.08), ("primary", 0.125))
    assert parse_class_max_grade("") == ()
    # an entry for the exact link class wins over its base class
    wh = WhParams(class_max_grade=parse_class_max_grade("motorway=8,motorway_link=10"))
    assert class_max_grade(wh, "motorway_link") == 0.10
    assert class_max_grade(wh, "motorway") == 0.08


@pytest.mark.parametrize("highway,length,grade,expected", [
    ("primary", 44.0, 0.126, "approach"),       # Frankfurter Allee: 12.6 % on 44 m
    ("primary_link", 21.0, 0.405, "approach"),  # Neckartalstraße: 40.5 % on 21 m
    ("residential", 44.0, 0.126, "short"),      # steep residential streets exist
    ("primary", 150.0, 0.13, "done"),           # long ways keep their own profile
    ("primary", 44.0, 0.08, "short"),           # plausible
])
def test_steep_for_road_class(highway, length, grade, expected):
    st = stats(length, grade)
    kind, _ = classify_way(st, task(highway), WhParams())
    assert kind == expected
    assert ("class_max_grade" in st) == (expected == "approach")


def test_uncertain_way_at_a_bridge_runs_between_its_neighbours():
    st = stats(60.0, 0.05, uncert=0.028)
    assert classify_way(st, task("residential", adjacent=True), WhParams())[0] == "approach"
    assert st["approach_reason"] == "unsicher an Brücke"
    # same uncertainty away from bridges: anchored as usual
    assert classify_way(stats(60.0, 0.05, uncert=0.028), task("residential"), WhParams())[0] == "short"
    # at a bridge but certain: own profile
    assert classify_way(stats(60.0, 0.05, uncert=0.01), task("residential", adjacent=True), WhParams())[0] == "short"


def test_choice_after_the_interpolation():
    own = {"gradient_wh": 0.405, "grade_wh_net": 0.405}
    flat = {"gradient_wh": 0.01, "grade_wh_net": 0.01}
    steep = {"gradient_wh": 0.30, "grade_wh_net": 0.30}
    # too steep for the class: straight line if plausible, else no value
    assert approach_choice(own, flat, 0.12, 0.10) == "interp"
    assert approach_choice(own, steep, 0.12, 0.10) == "none"
    assert approach_choice(own, None, 0.12, 0.10) == "none"
    # ordinary approach: keeps its own profile if the straight line does not help
    assert approach_choice({"gradient_wh": 0.05, "grade_wh_net": 0.05}, steep, None, 0.10) == "own"
    assert approach_choice({"gradient_wh": 0.05, "grade_wh_net": 0.05}, flat, None, 0.10) == "interp"
    # a primary between neighbours 11 % apart is plausible for its class (limit 12 %)
    eleven = {"gradient_wh": 0.11, "grade_wh_net": 0.11}
    assert approach_choice(own, eleven, 0.12, 0.10) == "interp"


def run(tmp: Path, dem: Path, pbf: Path, name: str, *extra: str) -> tuple[dict[int, dict], dict]:
    out, diag = tmp / f"{name}.csv", tmp / f"{name}_diagnose.json"
    subprocess.run(
        [sys.executable, str(ROOT / "way_gradients.py"), "--pbf", str(pbf), "--dem", f"mapterhorn:{dem}",
         "--dem-zoom", "14", "--target-crs", "EPSG:25833", "--out", str(out), "--diagnose-json", str(diag),
         "--varianten", "netzk80,netz15_ohne_trend", *extra],
        check=True, cwd=ROOT, capture_output=True, text=True,
    )
    rows = {int(r["osm_id"]): r for r in csv.DictReader(open(out, encoding="utf-8"))}
    return rows, json.loads(diag.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def trough(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("plausi")
    dem = make_dem_dir(tmp / "dem", zooms=(14,), noise_m=0.03)
    pbf = tmp / "plausi.osm.pbf"
    ids = make_pbf_plausi(pbf)
    return ids, run(tmp, dem, pbf, "an"), run(tmp, dem, pbf, "aus", "--wh-class-max-grade", "")


def test_link_between_two_levels_gets_no_value(trough):
    ids, (rows, diag), (rows_off, _) = trough
    assert float(rows_off[ids["ramp"]]["gradient_wh_pct"]) > 20.0, "without the rule the wall stays in the profile"
    ramp = rows[ids["ramp"]]
    assert ramp["gradient_wh_pct"] == ""  # even straight between floor and ground it would be ~30 %
    assert ramp["netzk80_gradient_pct"] == "" and ramp["netz15_ohne_trend_gradient_pct"] == ""
    entry = next(e for e in diag["zu_steil_fuer_klasse"] if e["way"] == ids["ramp"])
    assert entry["highway"] == "primary_link" and entry["limit_pct"] == 12.0 and entry["pct"] > 20.0
    # the roads on the floor and on the ground keep their values
    assert float(rows[ids["floor"]]["gradient_wh_pct"]) < 4.0
    assert float(rows[ids["ground"]]["gradient_wh_pct"]) < 4.0


def test_road_across_the_trough_runs_straight_between_its_neighbours(trough):
    ids, (rows, _), (rows_off, _) = trough
    across, off = rows[ids["across"]], rows_off[ids["across"]]
    assert float(off["gradient_wh_pct"]) > 12.0, "without the rule the trough stays in the profile"
    assert float(across["gradient_wh_pct"]) == pytest.approx(2.0, abs=0.6)  # terrain rises 2 % to the east
    assert across["is_anchored"] == "1"
    assert float(across["netzk80_gradient_pct"]) == pytest.approx(2.0, abs=0.6)
