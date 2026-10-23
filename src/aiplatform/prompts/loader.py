"""Versioned prompt files with YAML front matter (layer 02)."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

_FRONT = re.compile(r"\A---\n(.*?)\n---\n?(.*)\Z", re.DOTALL)


class PromptError(ValueError):
    """Raised for malformed or missing prompt files."""


class PromptMeta(BaseModel):
    id: str
    version: str
    owner: str
    description: str


class PromptFile(BaseModel):
    meta: PromptMeta
    body: str
    content_hash: str  # sha256 of the raw file bytes: changes whenever anything changes


def parse_prompt(raw: str, *, source: str = "<string>") -> PromptFile:
    match = _FRONT.match(raw)
    if not match:
        raise PromptError(f"{source}: missing YAML front matter")
    try:
        meta = PromptMeta.model_validate(yaml.safe_load(match.group(1)) or {})
    except ValidationError as exc:
        raise PromptError(f"{source}: invalid front matter: {exc}") from exc
    return PromptFile(
        meta=meta,
        body=match.group(2).strip("\n"),
        content_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
    )


class PromptStore:
    """Loads every `*.md` prompt in a directory and indexes it by id."""

    def __init__(self, directory: Path) -> None:
        if not directory.is_dir():
            raise PromptError(f"prompts directory not found: {directory}")
        self._prompts: dict[str, PromptFile] = {}
        for path in sorted(directory.glob("*.md")):
            prompt = parse_prompt(path.read_text(encoding="utf-8"), source=str(path))
            if prompt.meta.id in self._prompts:
                raise PromptError(f"duplicate prompt id {prompt.meta.id!r} in {path}")
            self._prompts[prompt.meta.id] = prompt

    def get(self, prompt_id: str) -> PromptFile:
        try:
            return self._prompts[prompt_id]
        except KeyError as exc:
            raise PromptError(f"unknown prompt id: {prompt_id!r}") from exc

    def ids(self) -> list[str]:
        return sorted(self._prompts)
