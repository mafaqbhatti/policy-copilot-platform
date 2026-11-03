from __future__ import annotations

import pytest
from evals.runner.router_eval import check_router_thresholds, run_router_eval

from aiplatform.router.rules import RuleRouter, classify_intent, features_for
from tests.integration.agent_helpers import ROOT

MODELS = {"fast": "m-fast", "standard": "m-std", "strong": "m-strong"}


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("hello", "smalltalk"),
        ("Thanks!", "smalltalk"),
        ("hello, how many leave days do I get?", "policy_question"),
        ("thanks, and what about carry over?", "policy_question"),
        ("Please create a ticket for my monitor", "ticket_action"),
        ("what is the status of ticket T-5", "ticket_action"),
        ("What is the leave policy?", "policy_question"),
        ("hi " * 40, "policy_question"),  # long text is never smalltalk
    ],
)
def test_intent(text: str, intent: str) -> None:
    assert classify_intent(text) == intent


def route(text: str, *, tools: bool = False, hist: int = 0, cheaper: bool = True, long: int = 3000):  # type: ignore[no-untyped-def]
    router = RuleRouter(MODELS, allow_cheaper=cheaper, long_input_chars=long)
    return router.route(features_for(text, history_messages=hist, needs_tools=tools))


def test_rules_and_precedence() -> None:
    assert route("hello").tier == "fast" and route("hello").rule_id == "smalltalk"
    assert route("What is the leave policy?").tier == "standard"
    assert route("compare these two policies").tier == "strong"
    assert route("x" * 3001).rule_id == "long_input"
    assert route("hello", tools=True).tier == "standard"  # tools never run on the cheap tier
    assert route("compare these and close the ticket", tools=True).tier == "strong"


def test_decisions_name_a_rule_and_a_model_and_hold_no_text() -> None:
    d = route("hello")
    assert d.model == "m-fast" and d.rule_id and d.reasons == ["smalltalk"]
    assert "hello" not in d.model_dump_json()
    assert d.trace_attributes() == {
        "route.tier": "fast", "route.would_use": "fast", "route.rule": "smalltalk",
        "route.intent": "smalltalk",
    }  # fmt: skip


def test_cheaper_tiers_are_clamped_and_the_wish_is_recorded() -> None:
    d = route("hello", cheaper=False)
    assert d.tier == "standard" and d.would_use == "fast" and d.model == "m-std"
    assert "cheaper_tiers_disabled" in d.reasons
    strong = route("compare these", cheaper=False)
    assert strong.tier == "strong"  # only cheaper tiers are clamped


def test_router_eval_meets_thresholds_and_can_fail() -> None:
    import yaml  # noqa: PLC0415

    t = yaml.safe_load((ROOT / "evals" / "thresholds.yaml").read_text())["router"]
    report = run_router_eval(ROOT / "evals" / "datasets" / "router.jsonl")
    assert check_router_thresholds(report, t) == []
    assert report.under_routing_rate == 0.0 and report.n_cases >= 40
    worse = report.model_copy(update={"under_routing_rate": 0.2, "intent_accuracy": 0.5})
    assert len(check_router_thresholds(worse, t)) == 2
