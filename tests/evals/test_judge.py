import pytest
from evals.runner.judge import JudgeNotCalibratedError, calibrate, require_calibrated


def labels(n: int, flips: int) -> tuple[list[bool], list[bool]]:
    human = [i % 2 == 0 for i in range(n)]
    judge = [(not h) if i < flips else h for i, h in enumerate(human)]
    return human, judge


def test_fewer_than_30_labels_is_refused() -> None:
    result = calibrate(*labels(29, 0))
    assert not result.passed and "29" in result.reason
    with pytest.raises(JudgeNotCalibratedError):
        require_calibrated(result)


def test_good_agreement_on_30_labels_is_allowed() -> None:
    result = calibrate(*labels(30, 2))
    assert result.passed and result.agreement > 0.9
    require_calibrated(result)


def test_poor_agreement_is_refused() -> None:
    assert not calibrate(*labels(40, 12)).passed


def test_a_judge_that_always_says_pass_fails_kappa_even_with_high_raw_agreement() -> None:
    human = [True] * 28 + [False] * 2
    result = calibrate(human, [True] * 30)
    assert result.agreement > 0.9 and not result.passed


def test_empty_and_mismatched_inputs() -> None:
    assert not calibrate([], []).passed
    with pytest.raises(ValueError):
        calibrate([True], [])
