"""
Kennzahlen des synthetischen Benchmarks.
"""

import numpy as np

from synthetic_benchmark import hbefa_class


def test_hbefa_classes_with_bounds_at_1_3_5_percent():
    got = hbefa_class([0.5, -0.99, 1.0, -2.9, 3.0, 4.99, -5.0, 12.0, float("nan")])
    assert np.array_equal(got[:-1], [0, 0, 2, -2, 4, 4, -6, 6])
    assert np.isnan(got[-1])
