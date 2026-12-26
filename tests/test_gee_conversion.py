import numpy as np

from s5p_grits.gee import FILL_VALUE


def test_fill_value_is_distinct_from_scientific_range():
    assert np.isfinite(FILL_VALUE)
    assert FILL_VALUE < -1e30
