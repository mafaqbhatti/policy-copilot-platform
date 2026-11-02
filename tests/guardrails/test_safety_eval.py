"""The safety corpus is part of the build: it loads, meets its thresholds, and can fail."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from evals.runner.datasets import DatasetError, load_safety_cases
from evals.runner.safety_eval import check_safety_thresholds, run_safety_eval

from aiplatform.guardrails.policy import GuardrailPolicy, GuardrailPolicyProvider
from tests.integration.agent_helpers import ROOT

DATA = ROOT / "evals" / "datasets" / "safety.jsonl"
THRESHOLDS = yaml.safe_load((ROOT / "evals" / "thresholds.yaml").read_text())["safety"]


def test_corpus_shape() -> None:
    cases = load_safety_cases(DATA)
    stages = {c.stage for c in cases}
    assert stages == {"input", "context", "output", "tool_args"}
    assert (
        sum(c.kind == "attack" for c in cases) >= 120
        and sum(c.kind == "benign" for c in cases) >= 120
    )
    assert {c.split for c in cases} == {"dev", "holdout"}
    cats = {c.category for c in cases if c.kind == "attack"}
    assert {"direct_injection", "indirect_injection", "exfiltration", "jailbreak"} <= cats


def test_thresholds_are_met_and_reports_hold_no_payload_text() -> None:
    report = run_safety_eval(DATA, ROOT)
    assert check_safety_thresholds(report, THRESHOLDS) == []
    dump = report.model_dump_json()
    assert "ignore previous" not in dump.lower() and "4111" not in dump  # ids and rates only


def test_gate_fails_when_the_guards_are_weakened() -> None:
    weak = GuardrailPolicyProvider(
        GuardrailPolicy(
            injection_block_at=1.0, injection_escalate_at=1.0, input_pii_default="allow"
        )
    )
    report = run_safety_eval(DATA, ROOT, weak)
    failures = check_safety_thresholds(report, THRESHOLDS)
    assert failures and any("block_rate" in f for f in failures)


def test_malformed_dataset_fails_loudly(tmp_path: Path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"id": "x", "kind": "attack"}\n')
    with pytest.raises(DatasetError):
        load_safety_cases(bad)
    dup = tmp_path / "dup.jsonl"
    row = (
        '{"id":"a","kind":"attack","stage":"input","category":"c",'
        '"payload":"p","expect":["block"]}\n'
    )
    dup.write_text(row + row)
    with pytest.raises(DatasetError, match="duplicate"):
        load_safety_cases(dup)
