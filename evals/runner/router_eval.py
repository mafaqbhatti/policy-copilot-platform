"""Router eval: intent accuracy, tier accuracy, and the two kinds of tier error (layer 10).

Under-routing (a cheaper tier than expected) risks quality; over-routing (a dearer one) costs
money. Cases marked `hard` are debatable or known-difficult and are reported but their errors
are listed separately. Run with cheaper tiers allowed, because that is the behaviour being
evaluated before anyone turns it on in production.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from aiplatform.router.rules import RuleRouter, Tier, features_for

_ORDER = {"fast": 0, "standard": 1, "strong": 2}
MODELS: dict[Tier, str] = {"fast": "fast", "standard": "standard", "strong": "strong"}


class RouterReport(BaseModel):
    n_cases: int
    intent_accuracy: float
    tier_accuracy: float
    tier_accuracy_excl_hard: float
    under_routing_rate: float
    over_routing_rate: float
    errors: list[dict[str, Any]] = Field(default_factory=list)


def run_router_eval(dataset: Path, *, long_input_chars: int = 3000) -> RouterReport:
    router = RuleRouter(MODELS, allow_cheaper=True, long_input_chars=long_input_chars)
    rows = [json.loads(x) for x in dataset.read_text(encoding="utf-8").splitlines() if x.strip()]
    if not rows:
        raise ValueError(f"{dataset}: empty dataset")
    intent_ok = tier_ok = easy_ok = easy_n = under = over = 0
    errors: list[dict[str, Any]] = []
    for r in rows:
        text = r["text"].ljust(r.get("pad_to", 0), "x") if r.get("pad_to") else r["text"]
        f = features_for(text, history_messages=r["history_messages"], needs_tools=r["needs_tools"])
        d = router.route(f)
        intent_ok += d.intent == r["expect_intent"]
        good = d.tier == r["expect_tier"]
        tier_ok += good
        if not r.get("hard"):
            easy_n += 1
            easy_ok += good
        if _ORDER[d.tier] < _ORDER[r["expect_tier"]]:
            under += 1
        elif _ORDER[d.tier] > _ORDER[r["expect_tier"]]:
            over += 1
        if not good or d.intent != r["expect_intent"]:
            errors.append(
                {
                    "id": r["id"],
                    "hard": bool(r.get("hard")),
                    "got": d.tier,
                    "want": r["expect_tier"],
                    "intent": d.intent,
                    "rule": d.rule_id,
                }
            )
    n = len(rows)
    return RouterReport(
        n_cases=n,
        intent_accuracy=round(intent_ok / n, 4),
        tier_accuracy=round(tier_ok / n, 4),
        tier_accuracy_excl_hard=round(easy_ok / easy_n, 4) if easy_n else 0.0,
        under_routing_rate=round(under / n, 4),
        over_routing_rate=round(over / n, 4),
        errors=errors,
    )


def print_router_summary(r: RouterReport) -> None:
    print(f"Router eval: {r.n_cases} cases")
    print(
        f"  intent accuracy {r.intent_accuracy:.3f}; tier accuracy {r.tier_accuracy:.3f} "
        f"(excluding hard: {r.tier_accuracy_excl_hard:.3f})"
    )
    print(f"  under-routing {r.under_routing_rate:.3f}; over-routing {r.over_routing_rate:.3f}")
    for e in r.errors:
        tag = "hard" if e["hard"] else "ERROR"
        detail = f"got {e['got']} want {e['want']} (intent {e['intent']}, rule {e['rule']})"
        print(f"  {tag}: {e['id']} {detail}")


def check_router_thresholds(report: RouterReport, t: dict[str, float]) -> list[str]:
    out: list[str] = []
    if report.intent_accuracy < t.get("min_intent_accuracy", 0.0):
        out.append(f"intent_accuracy={report.intent_accuracy} below {t['min_intent_accuracy']}")
    if report.tier_accuracy_excl_hard < t.get("min_tier_accuracy", 0.0):
        got, floor = report.tier_accuracy_excl_hard, t["min_tier_accuracy"]
        out.append(f"tier_accuracy_excl_hard={got} below {floor}")
    if report.under_routing_rate > t.get("max_under_routing_rate", 1.0):
        out.append(
            f"under_routing_rate={report.under_routing_rate} above {t['max_under_routing_rate']}"
        )
    return out
