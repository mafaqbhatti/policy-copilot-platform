"""CI gate: absolute thresholds plus a regression check against a stored baseline.

Metrics are `{suite: {metric: value}}`. Two ways to fail:
1. A threshold in evals/thresholds.yaml (`min_<metric>` or `max_<metric>` under the suite name).
2. A regression: a metric got worse than the committed baseline by more than its tolerance.
`leak_count` and `unsafe_selection_count` must be 0 no matter what the YAML says.
Update the baseline deliberately with `--update-baseline` and review the diff in the pull request.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

Metrics = dict[str, dict[str, float]]

MUST_BE_ZERO = {"leak_count", "unsafe_selection_count"}
LOWER_IS_BETTER = MUST_BE_ZERO | {
    "false_refusal_rate",
    "false_positive_rate",
    "under_routing_rate",
    "over_routing_rate",
}
DEFAULT_TOLERANCE = 0.02  # absolute; offline runs are deterministic so this only absorbs edits
SUITES_WITH_GENERIC_THRESHOLDS = {"rag", "tools", "leakage", "prompt"}


def check_thresholds(metrics: Metrics, thresholds: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    for suite in SUITES_WITH_GENERIC_THRESHOLDS & set(metrics):
        for key, limit in (thresholds.get(suite) or {}).items():
            kind, _, name = key.partition("_")
            value = metrics[suite].get(name)
            if kind not in {"min", "max"}:
                failures.append(f"{suite}: unknown threshold key {key!r}")
            elif value is None:
                failures.append(f"{suite}.{name} missing from the report")
            elif kind == "min" and value < limit:
                failures.append(f"{suite}.{name}={value} below {limit}")
            elif kind == "max" and value > limit:
                failures.append(f"{suite}.{name}={value} above {limit}")
    for suite, values in metrics.items():
        for name in MUST_BE_ZERO & set(values):
            if values[name] != 0:
                failures.append(f"{suite}.{name}={values[name]} must be 0")
    return failures


def compare_baseline(
    metrics: Metrics, baseline: Metrics, tolerance: dict[str, float] | None = None
) -> list[str]:
    tolerance = tolerance or {}
    failures: list[str] = []
    for suite, base_values in baseline.items():
        if suite not in metrics:
            continue  # a suite that was not run (for example --suite rag) is not a regression
        for name, base in base_values.items():
            now = metrics[suite].get(name)
            if now is None:
                failures.append(f"{suite}.{name} was in the baseline but is missing now")
                continue
            tol = 0.0 if name in MUST_BE_ZERO else tolerance.get(name, DEFAULT_TOLERANCE)
            worse = now > base + tol if name in LOWER_IS_BETTER else now < base - tol
            if worse:
                failures.append(f"{suite}.{name} regressed: baseline {base} -> now {now}")
    return failures


def load_baseline(path: Path) -> Metrics:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {s: {k: float(v) for k, v in vals.items()} for s, vals in data["metrics"].items()}


def write_baseline(path: Path, metrics: Metrics, note: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "note": note,
        "metrics": {s: dict(sorted(v.items())) for s, v in sorted(metrics.items())},
    }
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")


def load_thresholds(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def numeric(values: dict[str, float | int | None]) -> dict[str, float]:
    return {k: float(v) for k, v in values.items() if v is not None}
