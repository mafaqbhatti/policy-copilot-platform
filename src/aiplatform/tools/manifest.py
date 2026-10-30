"""Load platform tool manifests from YAML."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel

from aiplatform.tools.types import ToolManifest


class _File(BaseModel):
    tools: list[ToolManifest]


def load_manifests(path: Path) -> list[ToolManifest]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return _File.model_validate(data).tools
