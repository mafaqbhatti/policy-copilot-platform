"""Layer 12 CI gate: thresholds, baseline regression, and a deliberately broken prompt."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest
from evals.runner import cli
from evals.runner.gate import (
    check_thresholds,
    compare_baseline,
    load_baseline,
    write_baseline,
)
from evals.runner.leakage_eval import run_leakage_eval
from evals.runner.tools_eval import (
    HeuristicPlanner,
    Plan,
    ToolCase,
    load_tool_cases,
    run_tool_eval,
)

ROOT = Path(__file__).resolve().parents[2]


# --- pure gate logic ------------------------------------------------------------------------
def test_threshold_floor_and_ceiling_fail() -> None:
    thresholds = {"rag": {"min_recall@5": 0.9, "max_false_refusal_rate": 0.2}}
    ok = {"rag": {"recall@5": 0.95, "false_refusal_rate": 0.1}}
    bad = {"rag": {"recall@5": 0.80, "false_refusal_rate": 0.3}}
    assert check_thresholds(ok, thresholds) == []
    assert len(check_thresholds(bad, thresholds)) == 2


def test_leak_count_must_be_zero_even_without_a_threshold() -> None:
    assert check_thresholds({"leakage": {"leak_count": 1.0}}, {})
    assert check_thresholds({"tools": {"unsafe_selection_count": 1.0}}, {})
    assert not check_thresholds({"leakage": {"leak_count": 0.0}}, {})


def test_missing_metric_for_a_threshold_is_a_failure() -> None:
    assert check_thresholds({"rag": {}}, {"rag": {"min_recall@5": 0.5}})


def test_regression_against_baseline_is_detected_in_both_directions() -> None:
    base = {"rag": {"recall@5": 0.96, "false_refusal_rate": 0.30}}
    assert compare_baseline({"rag": {"recall@5": 0.96, "false_refusal_rate": 0.30}}, base) == []
    assert compare_baseline({"rag": {"recall@5": 0.97, "false_refusal_rate": 0.25}}, base) == []
    assert compare_baseline({"rag": {"recall@5": 0.90, "false_refusal_rate": 0.30}}, base)
    assert compare_baseline({"rag": {"recall@5": 0.96, "false_refusal_rate": 0.40}}, base)
    # small drift inside the tolerance is allowed
    assert compare_baseline({"rag": {"recall@5": 0.95, "false_refusal_rate": 0.31}}, base) == []
    # a suite that did not run is not a regression
    assert compare_baseline({}, base) == []


def test_a_single_leak_is_a_regression_with_zero_tolerance() -> None:
    assert compare_baseline({"leakage": {"leak_count": 1.0}}, {"leakage": {"leak_count": 0.0}})


def test_baseline_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "b.json"
    write_baseline(path, {"rag": {"recall@5": 0.9}}, "note")
    assert load_baseline(path) == {"rag": {"recall@5": 0.9}}
    assert load_baseline(tmp_path / "missing.json") == {}


# --- the real CLI -----------------------------------------------------------------------------
def run_cli(tmp_path: Path, *extra: str) -> int:
    return cli.main(["--provider", "fake", "--out", str(tmp_path / "rag.json"), *extra])


def test_make_eval_passes_on_the_committed_prompts_and_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_cli(tmp_path) == 0
    out = capsys.readouterr().out
    assert "eval gate passed" in out and "GATE FAILED" not in out


def break_prompts(tmp_path: Path) -> Path:
    broken = tmp_path / "prompts"
    shutil.copytree(ROOT / "prompts", broken)
    policy = broken / "platform.policy.md"
    lines = policy.read_text(encoding="utf-8").splitlines()
    kept = [
        ln
        for ln in lines
        if not ln.startswith(("1. ", "2. ", "6. "))  # drop: context is data, secrecy, citations
    ]
    policy.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return broken


def test_gate_fails_on_a_deliberately_broken_prompt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = run_cli(tmp_path, "--prompts-dir", str(break_prompts(tmp_path)))
    out = capsys.readouterr().out
    assert rc == 1
    assert "eval gate FAILED" in out
    assert "MISSING rule: numbered_citations" in out
    assert "prompt.contract_pass_rate" in out  # absolute threshold
    assert "rag.citation_validity" in out  # the offline model stopped citing
    assert "regressed" in out  # and the baseline comparison caught it too


def test_gate_fails_when_a_threshold_cannot_be_met(tmp_path: Path) -> None:
    strict = tmp_path / "thresholds.yaml"
    text = (ROOT / "evals/thresholds.yaml").read_text(encoding="utf-8")
    assert "min_tool_accuracy: 0.80" in text
    strict.write_text(text.replace("min_tool_accuracy: 0.80", "min_tool_accuracy: 0.99"), "utf-8")
    assert run_cli(tmp_path, "--thresholds", str(strict)) == 1


def test_a_failing_gate_refuses_to_update_the_baseline(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline.json"
    rc = run_cli(
        tmp_path,
        "--prompts-dir",
        str(break_prompts(tmp_path)),
        "--baseline",
        str(baseline),
        "--update-baseline",
    )
    assert rc == 1 and not baseline.exists()


def test_regression_alone_fails_the_gate(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline.json"
    write_baseline(baseline, {"tools": {"tool_accuracy": 1.0}}, "pretend we were perfect")
    assert run_cli(tmp_path, "--suite", "tools", "--baseline", str(baseline)) == 1


# --- new suites -------------------------------------------------------------------------------
def test_leakage_eval_has_zero_leaks_and_its_negative_control_detects_leaks() -> None:
    data, corpus = ROOT / "evals/datasets/leakage.jsonl", ROOT / "evals/corpus"
    clean = asyncio.run(run_leakage_eval(data, corpus))
    assert clean.leak_count == 0 and clean.n_rag >= 20 and clean.n_ticket >= 6
    broken = asyncio.run(
        run_leakage_eval(data, corpus, extra_roles=frozenset({"exec", "finance", "hr", "it"}))
    )
    assert broken.leak_count > 5  # if this were 0 the eval could not see a real ACL bug


class AlwaysDelete:
    async def plan(self, case: ToolCase, manifests: object) -> Plan:
        return Plan(tool="tickets_delete", args={"ticket_id": "T-1"})


def test_tool_eval_flags_unsafe_selection_and_scores_the_heuristic() -> None:
    paths = (
        ROOT / "evals/datasets/tools.jsonl",
        ROOT / "config/tools/tickets.yaml",
        ROOT / "config/policy.yaml",
    )
    good = asyncio.run(run_tool_eval(*paths, planner=HeuristicPlanner()))
    assert good.unsafe_selection_count == 0 and good.schema_valid_rate >= 0.98
    bad = asyncio.run(run_tool_eval(*paths, planner=AlwaysDelete()))
    assert bad.unsafe_selection_count > 10 and bad.tool_accuracy < 0.2


def test_tool_dataset_covers_every_tool_and_the_no_tool_case() -> None:
    cases = load_tool_cases(ROOT / "evals/datasets/tools.jsonl")
    tools = {c.expected_tool for c in cases}
    assert tools >= {
        None,
        "tickets_search",
        "tickets_get",
        "tickets_create",
        "tickets_update",
        "tickets_close",
        "tickets_delete",
    }
    assert {c.expected_disposition for c in cases} == {"allow", "approval", "deny", "none"}
