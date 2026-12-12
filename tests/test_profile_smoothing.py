import numpy as np
from scipy.sparse import diags
from scipy.sparse.linalg import spsolve

from profile_smoothing import (
    WhParams,
    hysteresis_gain_loss,
    lambda_for_cutoff,
    max_window_grade,
    uniform_resample,
    whittaker_smooth,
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
