import math

import pytest

from nightshift.runner import TrialSummary
from nightshift.stats import zero_failure_upper
from nightshift.validator import Reason, Verdict
from nightshift.verdict import Decision, Outcome, Policy, decide, escalate


OK = Verdict(True, ())
BASELINE = TrialSummary(1, 1, 0, 0, 2)
CLEAN = TrialSummary(59, 0, 0, 0, 59)


def test_validation_precedes_reproduction() -> None:
    invalid = Verdict(False, (Reason("TEST_REMOVED", "a", ""), Reason("NON_TEST_FILE", "b", "")))
    assert decide(invalid, CLEAN, CLEAN) == Outcome(Decision.REJECTED, ("TEST_REMOVED", "NON_TEST_FILE"))
    assert decide(OK, CLEAN, CLEAN) == Outcome(Decision.NEEDS_HUMAN, ("flake not reproduced",))


def test_error_limit_precedes_failures() -> None:
    assert decide(OK, BASELINE, TrialSummary(7, 1, 2, 0, 10)) == Outcome(
        Decision.UNPROVEN, ("too many errored trials",)
    )
    assert decide(OK, BASELINE, TrialSummary(8, 1, 1, 0, 10)) == Outcome(
        Decision.REJECTED, ("still fails after fix",)
    )


@pytest.mark.parametrize("field", ["max_rate", "confidence", "max_error_rate"])
@pytest.mark.parametrize("value", [math.nextafter(0, 1), math.nextafter(1, 0)])
def test_policy_just_inside_bounds(field: str, value: float) -> None:
    assert getattr(Policy(**{field: value}), field) == value


@pytest.mark.parametrize(
    "field, interval",
    [("max_rate", "(0, 1]"), ("confidence", "(0, 1)"), ("max_error_rate", "[0, 1]")],
)
@pytest.mark.parametrize("value", [math.nextafter(0, -1), math.nextafter(1, 2), math.nan])
def test_policy_outside_bounds(field: str, interval: str, value: float) -> None:
    with pytest.raises(ValueError) as exc:
        Policy(**{field: value})
    assert str(exc.value) == f"{field} must be in {interval}"


@pytest.mark.parametrize("field, value", [("max_rate", 0), ("confidence", 0), ("confidence", 1)])
def test_policy_open_endpoints(field: str, value: float) -> None:
    with pytest.raises(ValueError, match=field):
        Policy(**{field: value})


@pytest.mark.parametrize("field, value", [("max_rate", 1), ("max_error_rate", 0), ("max_error_rate", 1)])
def test_policy_closed_endpoints(field: str, value: float) -> None:
    assert getattr(Policy(**{field: value}), field) == value


def test_no_candidate_trials_after_reproduction() -> None:
    empty = TrialSummary(0, 0, 0, 0, 0)
    assert decide(OK, CLEAN, empty).decision == Decision.NEEDS_HUMAN
    assert decide(OK, BASELINE, empty) == Outcome(
        Decision.UNPROVEN, ("no candidate trials",), 59
    )


def test_only_passes_count() -> None:
    outcome = decide(OK, BASELINE, TrialSummary(58, 0, 1, 0, 59))
    assert outcome.decision == Decision.UNPROVEN
    assert outcome.trials_needed == 59
    assert decide(OK, BASELINE, CLEAN) == Outcome(Decision.VERIFIED)


@pytest.mark.parametrize('failed,needed', [(150, 59), (9, 59), (1, 448)])
def test_baseline_tied_threshold(failed: int, needed: int) -> None:
    baseline = TrialSummary(150 - failed, failed, 0, 0, 150)
    for n in (0, needed - 1):
        outcome = decide(OK, baseline, TrialSummary(n, 0, 0, 0, n))
        assert outcome.decision == Decision.UNPROVEN
        assert outcome.trials_needed == needed
    assert decide(OK, baseline, TrialSummary(needed, 0, 0, 0, needed)).decision == Decision.VERIFIED


def test_strict_custom_bound() -> None:
    policy = Policy(max_rate=zero_failure_upper(59, 0.9), confidence=0.9)
    assert decide(OK, BASELINE, CLEAN, policy).trials_needed == 60


@pytest.mark.parametrize("decision", list(Decision))
def test_escalation_only_requests_review(decision: Decision) -> None:
    original = Outcome(decision, ("prior",))
    assert escalate(original, "review") == Outcome(Decision.NEEDS_HUMAN, ("prior", "review"))
