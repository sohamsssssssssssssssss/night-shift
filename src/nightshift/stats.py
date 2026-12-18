"""Exact binomial confidence bounds for independent trials."""

import math


def _validate(k: int, n: int, confidence: float) -> None:
    if type(n) is not int or n <= 0:
        raise ValueError("n must be a positive integer")
    if type(k) is not int or not 0 <= k <= n:
        raise ValueError("k must be an integer between 0 and n")
    if not isinstance(confidence, (int, float)) or not 0 < confidence < 1:
        raise ValueError("confidence must be strictly between 0 and 1")


def zero_failure_upper(n: int, confidence: float) -> float:
    """Compute 1 - (1 - confidence)**(1/n) without subtractive cancellation."""
    _validate(0, n, confidence)
    return -math.expm1(math.log1p(-confidence) / n)


def _cdf(k: int, n: int, p: float) -> float:
    """Sum P(X <= k) in log-scaled terms to avoid overflowing coefficients."""
    log_p = math.log(p)
    log_q = math.log1p(-p)
    log_factorial = math.lgamma(n + 1)
    return math.fsum(
        math.exp(
            log_factorial - math.lgamma(i + 1) - math.lgamma(n - i + 1)
            + i * log_p + (n - i) * log_q
        )
        for i in range(k + 1)
    )


def _upper(k: int, n: int, confidence: float) -> float:
    if k == 0:
        return zero_failure_upper(n, confidence)
    if k == n:
        return 1.0

    # The CDF decreases with p. Keep the conservative endpoint on the right.
    left, right = 0.0, 1.0
    while left < (mid := (left + right) / 2) < right:
        if _cdf(k, n, mid) > 1 - confidence:
            left = mid
        else:
            right = mid
    return right


def cp_interval(k: int, n: int, confidence: float) -> tuple[float, float]:
    """Return lower and upper Clopper–Pearson limits at confidence per side."""
    _validate(k, n, confidence)
    return 1 - _upper(n - k, n, confidence), _upper(k, n, confidence)


def is_proven_fixed(failures: int, n: int, max_rate: float, confidence: float) -> bool:
    """Require the one-sided upper bound to be strictly below max_rate."""
    _validate(failures, n, confidence)
    if type(max_rate) not in (int, float) or not 0 <= max_rate <= 1:
        raise ValueError("max_rate must be between 0 and 1")
    return _upper(failures, n, confidence) < max_rate
