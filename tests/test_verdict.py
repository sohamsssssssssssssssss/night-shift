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


@pytest.mark.parametrize("confidence", [0, 1, -0.1, 1.1, float("nan")])
def test_invalid_policy_confidence(confidence: float) -> None:
    with pytest.raises(ValueError, match="confidence"):
        Policy(confidence=confidence)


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


def test_strict_custom_bound() -> None:
    policy = Policy(max_rate=zero_failure_upper(59, 0.9), confidence=0.9)
    assert decide(OK, BASELINE, CLEAN, policy).trials_needed == 60


@pytest.mark.parametrize("decision", list(Decision))
def test_escalation_only_requests_review(decision: Decision) -> None:
    original = Outcome(decision, ("prior",))
    assert escalate(original, "review") == Outcome(Decision.NEEDS_HUMAN, ("prior", "review"))
