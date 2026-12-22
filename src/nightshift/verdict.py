"""Deterministic decisions from validation and completed trial counts."""

from dataclasses import dataclass
from enum import StrEnum, auto

from nightshift.runner import TrialSummary
from nightshift.stats import is_proven_fixed, zero_failure_upper
from nightshift.validator import Verdict


class Decision(StrEnum):
    VERIFIED = auto()
    REJECTED = auto()
    UNPROVEN = auto()
    NEEDS_HUMAN = auto()


def _require_range(
    name: str, value: float, low: float, high: float, *, low_open: bool, high_open: bool
) -> None:
    # Require both comparisons to succeed so NaN is outside every interval.
    lower_ok = value > low if low_open else value >= low
    upper_ok = value < high if high_open else value <= high
    if not (lower_ok and upper_ok):
        left = "(" if low_open else "["
        right = ")" if high_open else "]"
        raise ValueError(f"{name} must be in {left}{low}, {high}{right}")


@dataclass(frozen=True)
class Policy:
    max_rate: float = 0.05
    confidence: float = 0.95
    max_error_rate: float = 0.10

    def __post_init__(self) -> None:
        _require_range("max_rate", self.max_rate, 0, 1, low_open=True, high_open=False)
        _require_range("confidence", self.confidence, 0, 1, low_open=True, high_open=True)
        _require_range("max_error_rate", self.max_error_rate, 0, 1, low_open=False, high_open=False)


@dataclass(frozen=True)
class Outcome:
    decision: Decision
    reasons: tuple[str, ...] = ()
    trials_needed: int | None = None


def _effective_rate(baseline: TrialSummary, policy: Policy) -> float:
    return min(policy.max_rate, baseline.failed / (baseline.passed + baseline.failed))


def minimum_passes(baseline: TrialSummary, policy: Policy = Policy()) -> int | None:
    if not baseline.failed:
        return None
    return _minimum_passes(_effective_rate(baseline, policy), policy.confidence)


def _minimum_passes(rate: float, confidence: float) -> int:
    """Find the first strictly sufficient total, including at exact ties."""
    low, high = 0, 1
    while zero_failure_upper(high, confidence) >= rate:
        low, high = high, high * 2
    while high - low > 1:
        mid = (low + high) // 2
        if zero_failure_upper(mid, confidence) < rate:
            high = mid
        else:
            low = mid
    return high


def decide(
    validation: Verdict, baseline: TrialSummary, candidate: TrialSummary, policy: Policy = Policy()
) -> Outcome:
    if not validation.ok:
        return Outcome(Decision.REJECTED, tuple(reason.code for reason in validation.reasons))
    if baseline.failed == 0 or baseline.total == 0:
        return Outcome(Decision.NEEDS_HUMAN, ("flake not reproduced",))
    if baseline.errored / baseline.total > policy.max_error_rate:
        return Outcome(Decision.NEEDS_HUMAN, ("too many errored baseline trials",))
    if candidate.total == 0:
        return Outcome(Decision.UNPROVEN, ("no candidate trials",), minimum_passes(baseline, policy))
    if candidate.errored / candidate.total > policy.max_error_rate:
        return Outcome(Decision.UNPROVEN, ("too many errored trials",))
    if candidate.failed > 0:
        return Outcome(Decision.REJECTED, ("still fails after fix",))
    if candidate.passed and is_proven_fixed(0, candidate.passed, _effective_rate(baseline, policy), policy.confidence):
        return Outcome(Decision.VERIFIED)
    return Outcome(Decision.UNPROVEN, ("insufficient passing trials",), minimum_passes(baseline, policy))


def escalate(outcome: Outcome, reason: str) -> Outcome:
    return Outcome(Decision.NEEDS_HUMAN, (*outcome.reasons, reason), outcome.trials_needed)
