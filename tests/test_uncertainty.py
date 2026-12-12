"""
Unsicherheit der robusten Steigung (grade_uncert_pct, uncert_lateral_pct).

(e) Ein 35-m-Way läuft 2 m neben der Wand eines 6 m tiefen Trogs. Sein eigenes
    Profil ist eben, aber 3 m weiter rechts läge er im Trog: hohe
    Querempfindlichkeit. Ein gleich langer Way im freien Gelände bleibt sicher,
    ein 1,3 km langer Way über einen Graben ebenfalls.
"""

import csv
import subprocess
import sys
from pathlib import Path

import pytest

from tests.synthetic import make_dem_dir, make_pbf_uncert

ROOT = Path(__file__).resolve().parents[1]


def run(tmp: Path, dem: Path, pbf: Path, name: str, *extra: str) -> dict[int, dict]:
    out = tmp / f"{name}.csv"
    subprocess.run(
        [sys.executable, str(ROOT / "way_gradients.py"), "--pbf", str(pbf), "--dem", f"mapterhorn:{dem}",
         "--dem-zoom", "14", "--target-crs", "EPSG:25833", "--out", str(out), *extra],
        check=True, cwd=ROOT, capture_output=True, text=True,
    )
    return {int(r["osm_id"]): r for r in csv.DictReader(open(out, encoding="utf-8"))}


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("uncert")
    dem = make_dem_dir(tmp / "dem", zooms=(14,), noise_m=0.03)
    pbf = tmp / "uncert.osm.pbf"
    ids = make_pbf_uncert(pbf)
    return ids, {
        "default": run(tmp, dem, pbf, "default"),
        "no_lateral": run(tmp, dem, pbf, "no_lateral", "--uncert-lateral-m", "0"),
    }


def f(row, col):
    return float(row[col])


def test_way_next_to_wall_is_uncertain(results):
    ids, res = results
    row = res["default"][ids["wall"]]
    assert f(row, "gradient_wh_pct") < 1.0, "das eigene Profil ist eben"
    assert f(row, "uncert_lateral_pct") > 3.0
    assert f(row, "grade_uncert_pct") >= f(row, "uncert_lateral_pct")


def test_open_terrain_and_long_ways_are_certain(results):
    ids, res = results
    assert f(res["default"][ids["control"]], "grade_uncert_pct") < 1.0
    assert f(res["default"][ids["control"]], "uncert_lateral_pct") < 0.3
    # Der Graben quert den langen Way rechtwinklig: seitlich versetzt sieht das
    # Profil gleich aus, und auf 1,3 km fällt der Zufallsanteil kaum ins Gewicht.
    assert f(res["default"][ids["long"]], "grade_uncert_pct") < 0.3


def test_without_lateral_offset_only_length_and_noise_count(results):
    ids, res = results
    row = res["no_lateral"][ids["wall"]]
    assert f(row, "uncert_lateral_pct") == 0.0
    assert f(row, "grade_uncert_pct") < 1.0
    # die übrigen Kennzahlen hängen nicht an der Unsicherheit
    for col in ("gradient_wh_pct", "grade_wh_net_pct", "noise_rms_m"):
        assert res["no_lateral"][ids["wall"]][col] == res["default"][ids["wall"]][col]
