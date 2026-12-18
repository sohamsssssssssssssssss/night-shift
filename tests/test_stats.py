import math

import pytest

from nightshift.stats import cp_interval, is_proven_fixed, zero_failure_upper


def test_zero_failures_one_sided() -> None:
    lower, upper = cp_interval(0, 100, 0.95)
    assert lower == 0
    assert upper == zero_failure_upper(100, 0.95)
    assert upper == pytest.approx(0.0295, abs=0.00005)


def test_all_failures() -> None:
    lower, upper = cp_interval(100, 100, 0.95)
    assert lower == pytest.approx(0.05 ** 0.01)
    assert upper == 1


def test_symmetry() -> None:
    lower, upper = cp_interval(3, 20, 0.95)
    opposite = cp_interval(17, 20, 0.95)
    assert opposite == pytest.approx((1 - upper, 1 - lower))


def test_interior_bounds_invert_binomial_tails() -> None:
    lower, upper = cp_interval(3, 10, 0.95)
    for p, counts in [(lower, range(3, 11)), (upper, range(4))]:
        tail = sum(math.comb(10, i) * p**i * (1 - p) ** (10 - i) for i in counts)
        assert tail == pytest.approx(0.05)


def test_proof_requires_strict_inequality() -> None:
    threshold = zero_failure_upper(100, 0.95)
    assert not is_proven_fixed(0, 100, threshold, 0.95)
    assert is_proven_fixed(0, 100, 0.03, 0.95)
    assert not is_proven_fixed(1, 100, 0.03, 0.95)


@pytest.mark.parametrize("k,n", [(-1, 10), (11, 10), (0, 0), (0, -1), (True, 2)])
def test_invalid_counts(k: int, n: int) -> None:
    with pytest.raises(ValueError):
        cp_interval(k, n, 0.95)


@pytest.mark.parametrize("confidence", [0, 1, -0.1, 1.1, math.nan])
def test_invalid_confidence(confidence: float) -> None:
    with pytest.raises(ValueError):
        cp_interval(1, 10, confidence)
    with pytest.raises(ValueError):
        zero_failure_upper(10, confidence)


@pytest.mark.parametrize("rate", [-0.01, 1.01, math.nan])
def test_invalid_threshold(rate: float) -> None:
    with pytest.raises(ValueError):
        is_proven_fixed(0, 10, rate, 0.95)
