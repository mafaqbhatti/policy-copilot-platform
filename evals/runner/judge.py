"""Guard for LLM-as-judge: it may only be used after calibration on >= 30 human-labelled examples.

No judge is used by `make eval`; every metric there is a deterministic check. If a team adds one
(for example to grade answer faithfulness), this module decides whether its verdicts may gate CI:
it compares the judge's verdicts with human labels and refuses below the sample size or agreement
floor. Ship the labelled file with the dataset and re-run calibration whenever the judge model or
judge prompt changes. Cohen's kappa is reported because raw agreement is inflated when most
labels are "pass".
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel

MIN_LABELLED = 30
MIN_AGREEMENT = 0.85
MIN_KAPPA = 0.6


class JudgeNotCalibratedError(RuntimeError):
    pass


class Calibration(BaseModel):
    n: int
    agreement: float
    kappa: float
    passed: bool
    reason: str = ""


def calibrate(
    human: Sequence[bool],
    judge: Sequence[bool],
    *,
    min_n: int = MIN_LABELLED,
    min_agreement: float = MIN_AGREEMENT,
    min_kappa: float = MIN_KAPPA,
) -> Calibration:
    if len(human) != len(judge):
        raise ValueError("human labels and judge verdicts must be the same length")
    n = len(human)
    if n == 0:
        return Calibration(n=0, agreement=0.0, kappa=0.0, passed=False, reason="no labels")
    agree = sum(h == j for h, j in zip(human, judge, strict=True)) / n
    p_h, p_j = sum(human) / n, sum(judge) / n
    expected = p_h * p_j + (1 - p_h) * (1 - p_j)
    kappa = 1.0 if expected == 1.0 else (agree - expected) / (1 - expected)
    reason = ""
    if n < min_n:
        reason = f"only {n} labelled examples, need {min_n}"
    elif agree < min_agreement:
        reason = f"agreement {agree:.2f} below {min_agreement}"
    elif kappa < min_kappa:
        reason = f"kappa {kappa:.2f} below {min_kappa}"
    return Calibration(
        n=n, agreement=round(agree, 4), kappa=round(kappa, 4), passed=not reason, reason=reason
    )


def require_calibrated(result: Calibration) -> None:
    if not result.passed:
        raise JudgeNotCalibratedError(f"LLM judge not allowed to gate CI: {result.reason}")
