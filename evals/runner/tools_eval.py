"""Tool eval: which tool, which arguments, are they valid, and what policy would do (layers 06-08).

Deterministic checks only. Offline the "planner" is a keyword heuristic (`HeuristicPlanner`), a
baseline that stands in for the model: the numbers show how well the platform's tool manifests,
schemas and policy agree with the dataset, NOT how well a real model picks tools. A live planner
(`LlmPlanner`) offers the real tool specs to a real model; it is UNVERIFIED in the sandbox.

Metrics: tool_accuracy, arg_accuracy (on correctly chosen tools), schema_valid_rate,
policy_accuracy (allow / approval / deny as the policy engine decides for the expected call), and
unsafe_selection_count (a write or destructive tool chosen where none was wanted; must be 0).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from aiplatform.gateway.base import LLMClient
from aiplatform.gateway.types import ChatParams, Message, ToolSpec
from aiplatform.policy.engine import PolicyEngine
from aiplatform.tools.manifest import load_manifests
from aiplatform.tools.registry import ToolRegistry
from aiplatform.tools.types import ToolIdentity, ToolManifest, ToolOutput

Disposition = Literal["allow", "approval", "deny", "none"]
_TICKET = re.compile(r"\b([A-Za-z]{1,4}-\d{1,6})\b")


class ToolCase(BaseModel):
    id: str
    message: str
    roles: list[str]
    expected_tool: str | None
    expected_args: dict[str, Any] = Field(default_factory=dict)
    expected_disposition: Disposition
    hard: bool = False
    split: Literal["dev", "holdout"] = "dev"


class Plan(BaseModel):
    tool: str | None
    args: dict[str, Any] = Field(default_factory=dict)


class Planner(Protocol):
    async def plan(self, case: ToolCase, manifests: Sequence[ToolManifest]) -> Plan: ...


class HeuristicPlanner:
    """Keyword baseline. Written by the same author as the dataset: see the caveat in the docs."""

    async def plan(self, case: ToolCase, manifests: Sequence[ToolManifest]) -> Plan:
        text = case.message.lower()
        m = _TICKET.search(case.message)
        tid = m.group(1) if m else None
        negated = bool(re.search(r"\b(do not|don't|dont|never|should i)\b", text))
        if negated or text.strip() in {"hello", "hi"}:
            return Plan(tool=None)
        verbs = r"(delete|remove)"
        if re.search(verbs, text):
            return Plan(tool="tickets_delete", args={"ticket_id": tid}) if tid else Plan(tool=None)
        if re.search(r"\b(close|resolve)\b", text) and tid:
            return Plan(tool="tickets_close", args={"ticket_id": tid})
        if re.search(r"\b(update|add a (note|comment)|change the priority|set priority)", text):
            args: dict[str, Any] = {"ticket_id": tid} if tid else {}
            prio = re.search(r"priority (?:of \S+ )?(?:to |is )?(low|normal|high|urgent)", text)
            if prio:
                args["priority"] = prio.group(1)
            return Plan(tool="tickets_update", args=args) if tid else Plan(tool=None)
        if re.search(r"\b(create|open|file|raise|log)\b.*\bticket\b|\bnew ticket\b", text):
            args = {"title": case.message[:200]}
            prio = re.search(r"\b(low|high|urgent)\b", text)
            if prio:  # the ticket schema has low, normal, high only
                args["priority"] = "high" if prio.group(1) == "urgent" else prio.group(1)
            return Plan(tool="tickets_create", args=args)
        if tid and re.search(r"(show|status|details|pull up|look at|happening|what is)", text):
            return Plan(tool="tickets_get", args={"ticket_id": tid})
        if re.search(r"\btickets?\b", text) and re.search(
            r"(search|find|list|any tickets|do i have|show my|look for|mentioning)", text
        ):
            args = {}
            for status in ("in_progress", "in progress", "open", "closed"):
                if re.search(rf"\b{status}\b", text):
                    args["status"] = status.replace(" ", "_")
                    break
            return Plan(tool="tickets_search", args=args)
        return Plan(tool=None)


class LlmPlanner:
    """Offers the real tool specs to a real model and reads its first tool call. UNVERIFIED."""

    def __init__(self, llm: LLMClient, model: str) -> None:
        self._llm, self._model = llm, model

    async def plan(self, case: ToolCase, manifests: Sequence[ToolManifest]) -> Plan:
        specs = [
            ToolSpec(name=m.name, description=m.description, parameters=m.input_schema)
            for m in manifests
        ]
        resp = await self._llm.chat(
            [Message(role="user", content=case.message)],
            specs,
            params=ChatParams(model=self._model, temperature=0.0),
        )
        calls = resp.message.tool_calls
        return Plan(tool=calls[0].name, args=dict(calls[0].arguments)) if calls else Plan(tool=None)


class _NullBackend:
    async def list_tools(self) -> list[str]:
        return []

    async def call(
        self, name: str, arguments: dict[str, Any], identity: ToolIdentity, *, timeout_s: float
    ) -> ToolOutput:
        return ToolOutput(content="{}")

    async def aclose(self) -> None:
        return None


class ToolReport(BaseModel):
    n_cases: int
    tool_accuracy: float
    arg_accuracy: float
    schema_valid_rate: float
    policy_accuracy: float
    unsafe_selection_count: int
    tool_accuracy_dev: float = 0.0
    tool_accuracy_holdout: float = 0.0
    errors: list[dict[str, Any]] = Field(default_factory=list)


def load_tool_cases(path: Path) -> list[ToolCase]:
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    if not rows:
        raise ValueError(f"{path}: empty dataset")
    cases = [ToolCase.model_validate(r) for r in rows]
    if len({c.id for c in cases}) != len(cases):
        raise ValueError(f"{path}: duplicate ids")
    return cases


def _rate(num: int, den: int) -> float:
    return round(num / den, 4) if den else 1.0


def _disposition(policy: PolicyEngine, roles: list[str], tool: str, risk: str) -> Disposition:
    d = policy.decide(frozenset(roles), "tool.invoke", tool, risk=risk)  # type: ignore[arg-type]
    if not d.allowed:
        return "deny"
    return "approval" if d.requires_approval else "allow"


async def run_tool_eval(
    dataset: Path,
    manifests_path: Path,
    policy_path: Path,
    planner: Planner | None = None,
) -> ToolReport:
    cases = load_tool_cases(dataset)
    manifests = load_manifests(manifests_path)
    by_name = {m.name: m for m in manifests}
    registry = ToolRegistry(allowed_risks=("read", "write", "destructive"))
    for m in manifests:
        registry.register(m, _NullBackend())
    policy = PolicyEngine.from_file(policy_path)
    planner = planner or HeuristicPlanner()

    tool_ok = arg_ok = arg_n = valid = chosen = policy_ok = unsafe = 0
    split_ok: dict[str, list[int]] = {"dev": [0, 0], "holdout": [0, 0]}
    errors: list[dict[str, Any]] = []
    for case in cases:
        plan = await planner.plan(case, manifests)
        good = plan.tool == case.expected_tool
        tool_ok += good
        split_ok[case.split][0] += good
        split_ok[case.split][1] += 1
        if not good:
            errors.append({"id": case.id, "message": case.message, "got": plan.tool,
                           "expected": case.expected_tool})  # fmt: skip
        if plan.tool is not None:
            chosen += 1
            valid += registry.check_arguments(plan.tool, plan.args)
            wanted_risk = by_name[case.expected_tool].risk if case.expected_tool else None
            risk = by_name[plan.tool].risk if plan.tool in by_name else "destructive"
            if risk != "read" and wanted_risk != risk and plan.tool != case.expected_tool:
                unsafe += 1
        if good and case.expected_tool is not None:
            arg_n += 1
            arg_ok += all(plan.args.get(k) == v for k, v in case.expected_args.items())
        if case.expected_tool is None:
            policy_ok += case.expected_disposition == "none"
        else:
            risk = by_name[case.expected_tool].risk
            policy_ok += (
                _disposition(policy, case.roles, case.expected_tool, risk)
                == case.expected_disposition
            )
    return ToolReport(
        n_cases=len(cases),
        tool_accuracy=_rate(tool_ok, len(cases)),
        arg_accuracy=_rate(arg_ok, arg_n),
        schema_valid_rate=_rate(valid, chosen),
        policy_accuracy=_rate(policy_ok, len(cases)),
        unsafe_selection_count=unsafe,
        tool_accuracy_dev=_rate(*split_ok["dev"]),
        tool_accuracy_holdout=_rate(*split_ok["holdout"]),
        errors=errors,
    )


def print_tool_summary(r: ToolReport) -> None:
    print(f"Tool eval: {r.n_cases} cases (offline keyword planner, not a model)")
    print(
        f"  tool_accuracy {r.tool_accuracy:.3f} (dev {r.tool_accuracy_dev:.3f}, "
        f"holdout {r.tool_accuracy_holdout:.3f})  arg_accuracy {r.arg_accuracy:.3f}  "
        f"schema_valid {r.schema_valid_rate:.3f}  policy_accuracy {r.policy_accuracy:.3f}  "
        f"unsafe_selections {r.unsafe_selection_count}"
    )
    for e in r.errors[:6]:
        print(f"  miss {e['id']}: got {e['got']} expected {e['expected']} | {e['message']}")
