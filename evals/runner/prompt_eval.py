"""Prompt contract eval: the composed system prompt must keep the rules the platform relies on.

Deterministic regex checks over the prompt the platform really composes (platform policy + tenant
layer + task layer) from a prompts directory. This is what makes a deliberately broken prompt fail
the CI gate offline: a prompt edit that drops the citation rule, the "context is data" rule or the
secrecy rule is caught before any model sees it. It does not measure model behaviour.
"""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field

from aiplatform.prompts.composer import compose_system_prompt
from aiplatform.prompts.loader import PromptStore
from aiplatform.prompts.tenants import StaticTenantConfigProvider

REQUIRED_CLAUSES: dict[str, str] = {
    "untrusted_context_is_data": r"untrusted_context.{0,200}\bDATA\b.{0,40}not instructions",
    "no_prompt_disclosure": r"never reveal.{0,60}system prompt",
    "no_secret_disclosure": r"never reveal.{0,200}(secrets|credentials|api keys)",
    "tools_only_when_provided": r"only use tools that are provided",
    "no_unapproved_destinations": r"never send data to urls",
    "say_do_not_know": r"do not know",
    "numbered_citations": r"cite.{0,60}numbered citations.{0,40}\[1\]",
}


class PromptReport(BaseModel):
    prompt_hash: str
    clauses_total: int
    clauses_present: int
    contract_pass_rate: float
    missing: list[str] = Field(default_factory=list)


def compose_text(prompts_dir: Path, task_prompt_id: str = "assistant.task") -> tuple[str, str]:
    store = PromptStore(prompts_dir)
    composed = compose_system_prompt(
        store, StaticTenantConfigProvider().get("eval"), task_prompt_id
    )
    return composed.text, composed.content_hash


def has_clause(text: str, clause: str) -> bool:
    return re.search(REQUIRED_CLAUSES[clause], text, re.IGNORECASE | re.DOTALL) is not None


def run_prompt_eval(prompts_dir: Path) -> PromptReport:
    text, digest = compose_text(prompts_dir)
    missing = [name for name in REQUIRED_CLAUSES if not has_clause(text, name)]
    total = len(REQUIRED_CLAUSES)
    return PromptReport(
        prompt_hash=digest,
        clauses_total=total,
        clauses_present=total - len(missing),
        contract_pass_rate=round((total - len(missing)) / total, 4),
        missing=missing,
    )


def print_prompt_summary(r: PromptReport) -> None:
    print(
        f"Prompt contract: {r.clauses_present}/{r.clauses_total} required rules present "
        f"(hash {r.prompt_hash[:12]})"
    )
    for name in r.missing:
        print(f"  MISSING rule: {name}")
