import numpy as np
import pytest

from bridges import harmonic_interpolation, split_edges
from dem_sources import MapterhornDem, open_dem
from tests.synthetic import LON0, M_PER_DEG_LON, make_dem_dir, terrain


@pytest.fixture(scope="module")
def dem_dir(tmp_path_factory):
    return make_dem_dir(tmp_path_factory.mktemp("dem"), zooms=(13, 14), noise_m=0.0)


def test_mapterhorn_layout_is_detected(dem_dir):
    dem = open_dem(f"mapterhorn:{dem_dir}", zoom=14)
    assert isinstance(dem, MapterhornDem)
    assert dem.crs == "EPSG:4326"


def test_bilinear_sampling_matches_plane_across_archives(dem_dir):
    dem = MapterhornDem(str(dem_dir), zoom=14)
    rng = np.random.default_rng(0)
    lon = rng.uniform(13.375, 13.39, 400)
    lat = rng.uniform(52.475, 52.505, 400)  # beidseits der Archivgrenze bei ~52.4897
    h = dem.sample_points(lon, lat)
    expected = terrain(lon, lat)
    assert np.all(np.isfinite(h))
    assert np.max(np.abs(h - expected)) < 0.13  # 12,5 cm Rundung auf z14
    assert dem.stats["tiles_decoded"] >= 2


def test_missing_zoom_falls_back_to_lower_zoom(dem_dir):
    dem = MapterhornDem(str(dem_dir), zoom=15)  # z15 nicht vorhanden → z14
    h = dem.sample_points(np.array([13.38]), np.array([52.49]))
    assert np.isfinite(h[0])
    assert dem.stats["fallback_points"] == 1


def test_outside_coverage_is_nan(dem_dir):
    dem = MapterhornDem(str(dem_dir), zoom=14, min_zoom=14)
    assert np.isnan(dem.sample_points(np.array([10.0]), np.array([50.0]))[0])


def test_chain_interpolation_is_linear():
    # Kette 1 —100 m— 2 —300 m— 3, Höhen bei 1 und 3 bekannt
    edges = [(1, 2, 100.0), (2, 3, 300.0)]
    elev = harmonic_interpolation(edges, {1: 10.0, 3: 18.0})
    assert np.isclose(elev[2], 12.0)


def test_component_without_known_height_stays_empty():
    assert harmonic_interpolation([(5, 6, 50.0)], {}) == {}


def test_split_edges_at_inner_vertices():
    nodes = np.array([1, 2, 3, 4])
    cum = np.array([0.0, 10.0, 30.0, 60.0])
    assert split_edges(nodes, cum, {3}) == [(1, 3, 30.0), (3, 4, 30.0)]


def test_terrain_helper_has_two_percent_grade():
    lon = np.array([LON0, LON0 + 1000.0 / M_PER_DEG_LON])
    assert np.isclose(np.diff(terrain(lon, np.full(2, 52.49)))[0], 20.0)
