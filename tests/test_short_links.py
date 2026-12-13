"""
Kurze Links: Netzkontext an Kreuzungen und Brückenpuffer nach Abstand.

(a) Ein 20-m-Link liegt über einer lokalen Senke im DEM, die Nachbarn sind eben.
    Verankert an den Nachbarhöhen soll die Scheinsteigung verschwinden.
(b) Eine echte 4-m-Stufe mit 55-m-Rampe: die Nachbarn tragen den Höhenunterschied,
    die Steigung muss erhalten bleiben.
(c) Ein Way endet 5,6 m vor einer Brücke (nicht verbunden), dahinter ein Graben.
    Der Puffer nach Abstand soll den Abfall am Ende ausblenden.
(d) Das Brückenende liegt in OSM 3 m zu früh, der Graben reicht in die 20-m-Zufahrt.
    Die Zufahrt soll wie die Brücke zwischen verlässlichen Knoten interpoliert werden.
"""

import csv
import subprocess
import sys
from pathlib import Path

import pytest

from tests.synthetic import make_dem_dir, make_pbf_links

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
    tmp = tmp_path_factory.mktemp("links")
    dem = make_dem_dir(tmp / "dem", zooms=(14,), noise_m=0.03)
    ids = make_pbf_links(tmp / "links.osm.pbf")
    pbf = tmp / "links.osm.pbf"
    return ids, {
        "default": run(tmp, dem, pbf, "default"),
        "no_anchor": run(tmp, dem, pbf, "no_anchor", "--wh-anchor-max-len-m", "0"),
        "no_buffer": run(tmp, dem, pbf, "no_buffer", "--wh-bridge-buffer-m", "0"),
        # all rules that let a way run straight between its neighbours switched off
        "no_approach": run(tmp, dem, pbf, "no_approach", "--wh-approach-max-len-m", "0",
                           "--wh-approach-layer-max-len-m", "0", "--wh-class-max-grade", "",
                           "--wh-bridge-uncert-max-pct", "1000"),
    }


def f(row, col):
    return float(row[col])


def test_pit_under_short_link_is_suppressed_by_network_context(results):
    ids, res = results
    raw = f(res["no_anchor"][ids["L1"]], "gradient_wh_pct")
    anchored = f(res["default"][ids["L1"]], "gradient_wh_pct")
    assert raw > 2.0, "ohne Verankerung sollte die Senke eine Scheinsteigung erzeugen"
    assert anchored < 0.5 * raw
    assert anchored < 2.0
    assert res["default"][ids["L1"]]["is_anchored"] == "1"


def test_real_ramp_is_kept(results):
    ids, res = results
    truth = 4.0 / 55.7 * 100
    anchored = f(res["default"][ids["ramp"]], "grade_wh_net_pct")
    raw = f(res["no_anchor"][ids["ramp"]], "grade_wh_net_pct")
    assert anchored == pytest.approx(truth, abs=1.0)
    assert abs(anchored - truth) <= abs(raw - truth) + 0.1


def test_long_neighbours_are_untouched(results):
    ids, res = results
    for role in ("A", "B"):
        assert res["default"][ids[role]]["is_anchored"] == "0"
        assert f(res["default"][ids[role]], "gradient_wh_pct") < 0.6


def test_buffer_by_distance_hides_drop_before_unconnected_bridge(results):
    ids, res = results
    with_buffer = res["default"][ids["T"]]
    without = res["no_buffer"][ids["T"]]
    assert with_buffer["is_bridge_adjacent"] == "1"
    assert f(without, "max_grade_wh_pct") > 0.6, "ohne Puffer sollte der Grabenrand durchschlagen"
    assert f(with_buffer, "max_grade_wh_pct") < 0.3


def test_short_bridge_approach_is_interpolated(results):
    ids, res = results
    raw = f(res["no_approach"][ids["P"]], "gradient_wh_pct")
    interp = res["default"][ids["P"]]
    assert raw > 10.0, "ohne Sonderbehandlung sollte der Graben die Zufahrt verfälschen"
    assert f(interp, "gradient_wh_pct") < 1.0
    assert interp["is_anchored"] == "1" and interp["is_bridge_adjacent"] == "1"
    assert f(res["default"][ids["bridge2"]], "gradient_wh_pct") < 1.0


def test_interpolated_values_carry_no_profile_uncertainty(results):
    ids, res = results
    row = res["default"]
    # Brücke und interpolierte Zufahrt: Wert aus der Interpolation, keine Profil-Unsicherheit
    assert row[ids["bridge2"]]["grade_uncert_pct"] == ""
    assert row[ids["P"]]["is_anchored"] == "1"
    assert row[ids["P"]]["grade_uncert_pct"] == ""
    # normale Ways haben einen Wert
    assert float(row[ids["E"]]["grade_uncert_pct"]) >= 0.0
