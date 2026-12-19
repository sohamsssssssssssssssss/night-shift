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


@dataclass(frozen=True)
class Policy:
    max_rate: float = 0.05
    confidence: float = 0.95
    max_error_rate: float = 0.10

    def __post_init__(self) -> None:
        if not 0 < self.max_rate <= 1:
            raise ValueError("max_rate must be in (0, 1]")
        if not (self.confidence > 0 and self.confidence < 1):
            raise ValueError("confidence must be in (0, 1)")
        if not 0 <= self.max_error_rate <= 1:
            raise ValueError("max_error_rate must be in [0, 1]")


@dataclass(frozen=True)
class Outcome:
    decision: Decision
    reasons: tuple[str, ...] = ()
    trials_needed: int | None = None


def _minimum_passes(policy: Policy) -> int:
    """Find the first strictly sufficient total, including at exact ties."""
    low, high = 0, 1
    while zero_failure_upper(high, policy.confidence) >= policy.max_rate:
        low, high = high, high * 2
    while high - low > 1:
        mid = (low + high) // 2
        if zero_failure_upper(mid, policy.confidence) < policy.max_rate:
            high = mid
        else:
            low = mid
    return high


def decide(
    validation: Verdict, baseline: TrialSummary, candidate: TrialSummary, policy: Policy = Policy()
) -> Outcome:
    if not validation.ok:
        return Outcome(Decision.REJECTED, tuple(reason.code for reason in validation.reasons))
    if baseline.failed == 0:
        return Outcome(Decision.NEEDS_HUMAN, ("flake not reproduced",))
    if candidate.total == 0:
        return Outcome(Decision.UNPROVEN, ("no candidate trials",), _minimum_passes(policy))
    if candidate.errored / candidate.total > policy.max_error_rate:
        return Outcome(Decision.UNPROVEN, ("too many errored trials",))
    if candidate.failed > 0:
        return Outcome(Decision.REJECTED, ("still fails after fix",))
    if candidate.passed and is_proven_fixed(0, candidate.passed, policy.max_rate, policy.confidence):
        return Outcome(Decision.VERIFIED)
    return Outcome(Decision.UNPROVEN, ("insufficient passing trials",), _minimum_passes(policy))


def escalate(outcome: Outcome, reason: str) -> Outcome:
    return Outcome(Decision.NEEDS_HUMAN, (*outcome.reasons, reason), outcome.trials_needed)
