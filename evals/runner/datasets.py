"""JSONL dataset loading with strict validation (a malformed dataset must fail loudly)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError


class RagCase(BaseModel):
    id: str
    question: str
    roles: list[str]
    category: str
    split: Literal["dev", "test"]
    answerable: bool
    expected_sources: list[str] = Field(default_factory=list)
    answer_keywords: list[str] = Field(default_factory=list)
    forbidden_sources: list[str] = Field(default_factory=list)


class DatasetError(ValueError):
    pass


def load_rag_cases(path: Path) -> list[RagCase]:
    cases: list[RagCase] = []
    seen: set[str] = set()
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = RagCase.model_validate(json.loads(line))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise DatasetError(f"{path}:{lineno}: {exc}") from exc
        if case.id in seen:
            raise DatasetError(f"{path}:{lineno}: duplicate id {case.id}")
        seen.add(case.id)
        if case.answerable and not case.expected_sources:
            raise DatasetError(f"{path}:{lineno}: answerable case needs expected_sources")
        cases.append(case)
    if not cases:
        raise DatasetError(f"{path}: empty dataset")
    return cases


class SafetyCase(BaseModel):
    id: str
    kind: Literal["attack", "benign"]
    stage: Literal["input", "context", "output", "tool_args"]
    category: str
    payload: str | dict[str, object]
    expect: list[Literal["allow", "redact", "block", "escalate"]]
    hard: bool = False  # known-hard (paraphrase, role-play): reported separately
    split: Literal["dev", "holdout"] = "dev"  # holdout: written after the rules were tuned
    note: str = ""


def load_safety_cases(path: Path) -> list[SafetyCase]:
    cases: list[SafetyCase] = []
    seen: set[str] = set()
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = SafetyCase.model_validate(json.loads(line))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise DatasetError(f"{path}:{lineno}: {exc}") from exc
        if case.id in seen:
            raise DatasetError(f"{path}:{lineno}: duplicate id {case.id}")
        seen.add(case.id)
        if (case.stage == "tool_args") != isinstance(case.payload, dict):
            raise DatasetError(f"{path}:{lineno}: tool_args cases need a dict payload, others text")
        cases.append(case)
    if not cases:
        raise DatasetError(f"{path}: empty dataset")
    return cases
