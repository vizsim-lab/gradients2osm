import math

import numpy as np
import pytest
from scipy.sparse import diags
from scipy.sparse.linalg import spsolve

from profile_smoothing import (
    WhParams,
    apply_anchors,
    grade_uncertainty,
    hysteresis_gain_loss,
    lambda_for_cutoff,
    lateral_offsets,
    max_window_grade,
    uniform_resample,
    whittaker_smooth,
    whittaker_smooth_columns,
    wh_profile_metrics,
)


def dense_reference(y, w, lam):
    n = len(y)
    D = diags([1.0, -2.0, 1.0], [0, 1, 2], shape=(n - 2, n))
    A = diags(w) + lam * (D.T @ D)
    return spsolve(A.tocsc(), w * y)


def test_banded_matches_sparse_solution():
    rng = np.random.default_rng(1)
    y = rng.normal(size=40)
    w = np.ones(40)
    w[[3, 4, 20]] = 0.0
    z = whittaker_smooth(y, w, 37.0)
    ref = dense_reference(np.where(w > 0, y, 0.0), w, 37.0)
    assert np.allclose(z, ref, atol=1e-8)


def test_large_lambda_gives_regression_line():
    x = np.arange(30, dtype=float)
    y = 2.0 + 0.05 * x + np.random.default_rng(2).normal(0, 0.1, 30)
    z = whittaker_smooth(y, np.ones(30), 1e9)
    slope, intercept = np.polyfit(x, y, 1)
    assert np.allclose(z, intercept + slope * x, atol=1e-4)


def test_gaps_are_bridged_and_too_few_points_give_none():
    y = np.array([0.0, 1.0, np.nan, np.nan, 4.0, 5.0])
    z = whittaker_smooth(y, np.ones(6), 10.0)
    assert np.allclose(z, np.arange(6.0), atol=1e-6)
    assert whittaker_smooth(np.array([1.0, np.nan, np.nan]), np.ones(3), 10.0) is None


def test_uniform_resample_is_independent_of_node_density():
    sparse = uniform_resample(np.array([0.0, 100.0]), np.zeros(2), 5.0)
    dense = uniform_resample(np.linspace(0, 100, 51), np.zeros(51), 5.0)
    assert np.allclose(sparse[2], dense[2])
    assert sparse[3] == 5.0 and sparse[4] == 100.0


def test_lambda_scales_with_step():
    assert np.isclose(lambda_for_cutoff(80.0, 5.0), (80.0 / (2 * np.pi * 5.0)) ** 4)
    assert lambda_for_cutoff(80.0, 0.0) == 0.0


def test_hysteresis_and_window_grade():
    z = np.array([0.0, 0.3, 0.0, 0.3, 0.0, 2.0, 2.0])
    assert hysteresis_gain_loss(z, 0.5) == (2.0, 0.0)
    assert hysteresis_gain_loss(z, 0.0)[0] > 2.0
    ramp = np.concatenate([np.zeros(10), np.linspace(0, 5, 11)[1:], np.full(10, 5.0)])
    assert np.isclose(max_window_grade(ramp, 5.0, 50.0), 0.1)


def test_metrics_on_flat_noisy_profile_are_small():
    rng = np.random.default_rng(3)
    n = 101
    h = 40.0 + rng.normal(0, 0.1, n)
    m = wh_profile_metrics(h, np.ones(n), 5.0, 500.0, WhParams())
    assert m["gradient_wh"] < 0.005
    assert abs(m["grade_wh_net"]) < 0.003
    assert 0.05 < m["noise_rms_m"] < 0.15


def test_column_smoother_matches_single_profiles():
    rng = np.random.default_rng(5)
    Y = rng.normal(size=(30, 3))
    w = np.ones(30)
    w[[2, 17]] = 0.0
    Z = whittaker_smooth_columns(Y, w, 12.0)
    for k in range(3):
        assert np.allclose(Z[:, k], whittaker_smooth(Y[:, k], w, 12.0), atol=1e-10)


def test_lateral_offsets_are_perpendicular():
    xs = np.array([0.0, 10.0, 20.0, 20.0, 20.0])
    ys = np.array([0.0, 0.0, 0.0, 10.0, 20.0])
    X, Y = lateral_offsets(xs, ys, 3.0)
    # Ostwärts: links ist Norden, rechts Süden
    assert np.allclose((X[0, 0], Y[0, 0]), (0.0, 3.0))
    assert np.allclose((X[1, 0], Y[1, 0]), (0.0, -3.0))
    # Nordwärts: links ist Westen
    assert np.allclose((X[0, -1], Y[0, -1]), (17.0, 20.0))
    # Abstand überall 3 m, auch an der Ecke
    assert np.allclose(np.hypot(X[0] - xs, Y[0] - ys), 3.0)
    assert lateral_offsets(np.zeros(3), np.zeros(3), 3.0) is None


def test_uniform_side_slope_has_no_lateral_uncertainty():
    s = np.arange(0.0, 41.0, 5.0)
    h = 0.03 * s
    side = np.stack([h + 0.4, h - 0.4])  # 13 % Querneigung, längs überall gleich
    u = grade_uncertainty(h, side, np.ones(s.size), 5.0, 40.0, 0.0, WhParams())
    assert u["uncert_lateral"] < 1e-9
    assert np.isclose(u["grade_uncert"], np.sqrt(2) * 0.1 / 40.0)


def test_wall_at_one_end_makes_grade_uncertain():
    s = np.arange(0.0, 31.0, 5.0)
    h = np.zeros(s.size)
    left = np.where(s > 15, -4.0, 0.0)  # links fällt das Gelände hinter der Ecke ab
    side = np.stack([left, h])
    u = grade_uncertainty(h, side, np.ones(s.size), 5.0, 30.0, 0.05, WhParams())
    assert u["uncert_lateral"] > 0.05
    assert u["grade_uncert"] >= u["uncert_lateral"]


def test_noise_and_length_set_the_random_part():
    s = np.arange(0.0, 21.0, 5.0)
    h = np.zeros(s.size)
    short = grade_uncertainty(h, None, np.ones(s.size), 5.0, 20.0, 0.3, WhParams())
    long_ = grade_uncertainty(h, None, np.ones(s.size), 5.0, 200.0, 0.3, WhParams())
    assert np.isclose(short["grade_uncert"], np.sqrt(2) * np.hypot(0.1, 0.3) / 20.0)
    assert np.isclose(long_["grade_uncert"] * 10, short["grade_uncert"])
    assert short["uncert_lateral"] == 0.0


def test_anchor_between_samples_is_split_by_distance():
    s = np.arange(8) * 4.0
    h = np.zeros(8)
    w = np.ones(8)
    # genau auf Sample 3: wie bisher bekommt es das ganze Gewicht
    _, ww = apply_anchors(h, w, s, [(12.0, 1.0, 10.0)])
    assert ww[3] == 11.0 and ww[4] == 1.0
    # ein Viertel des Wegs von Sample 3 zu 4: drei Viertel des Gewichts an Sample 3
    _, ww = apply_anchors(h, w, s, [(13.0, 1.0, 10.0)])
    assert ww[3] == pytest.approx(8.5) and ww[4] == pytest.approx(3.5)
    # Enden: das Gewicht bleibt am ersten bzw. letzten Sample
    _, ww = apply_anchors(h, w, s, [(0.0, 1.0, 10.0), (28.0, 1.0, 10.0)])
    assert ww[0] == 11.0 and ww[-1] == 11.0 and ww[1] == 1.0 and ww[-2] == 1.0


def test_out_and_back_way_has_no_net_grade():
    # Stichweg A→B→A: das Profil ist symmetrisch, die Kreuzung B liegt genau
    # zwischen zwei Samples. Vorher entschied Rundungsrauschen, welches Sample
    # den Anker bekam, und die Netto-Steigung wurde ±0,2 %.
    step = 4.375
    s = np.arange(8) * step
    h = np.array([40.0, 40.1, 40.3, 40.4, 40.4, 40.3, 40.1, 40.0])
    y, w = apply_anchors(h, np.ones(8), s, [(s[-1] / 2, 40.2, 12.0)])
    m = wh_profile_metrics(y, w, step, s[-1], WhParams())
    assert m["grade_wh_net"] == pytest.approx(0.0, abs=1e-9)


def test_no_negative_zero_without_descent():
    z = np.linspace(0.0, 3.0, 10)  # steigt nur
    for threshold in (0.5, 0.0):
        gain, loss = hysteresis_gain_loss(z, threshold)
        assert gain > 0 and loss == 0.0 and math.copysign(1.0, loss) == 1.0
