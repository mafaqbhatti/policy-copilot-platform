"""Tenant prompt configuration provider (trusted, admin-managed; never end-user input)."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

import yaml

from aiplatform.prompts.composer import TenantPromptConfig


class TenantConfigProvider(Protocol):
    def get(self, tenant_id: str) -> TenantPromptConfig: ...


class StaticTenantConfigProvider:
    """Reads tenant configs from a YAML file (`tenants: {<id>: {...}}`) with a safe default.

    The tenant id is never interpolated into the prompt; only configured fields are.
    """

    def __init__(
        self,
        tenants: dict[str, TenantPromptConfig] | None = None,
        default: TenantPromptConfig | None = None,
    ) -> None:
        self._tenants = tenants or {}
        self._default = default or TenantPromptConfig(tenant_name="your company")

    @classmethod
    def from_file(cls, path: Path) -> StaticTenantConfigProvider:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        tenants = {
            tid: TenantPromptConfig.model_validate(cfg)
            for tid, cfg in (raw.get("tenants") or {}).items()
        }
        return cls(tenants)

    def get(self, tenant_id: str) -> TenantPromptConfig:
        return self._tenants.get(tenant_id, self._default)
