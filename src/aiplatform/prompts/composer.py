"""Layered system-prompt composition (layer 02).

Order: platform policy (immutable) -> tenant config -> task prompt.
User input never enters the system layer; untrusted context goes in its own delimited,
non-system message.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import Any

from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
from pydantic import BaseModel, Field

from aiplatform.gateway.types import Message
from aiplatform.prompts.loader import PromptFile, PromptStore

PLATFORM_POLICY_ID = "platform.policy"
TENANT_PROMPT_ID = "tenant.default"
OPEN_TAG = "<untrusted_context"
CLOSE_TAG = "</untrusted_context>"
_MAX_TENANT_FIELD = 500


class TenantPromptConfig(BaseModel):
    """Trusted, admin-supplied tenant configuration. Never populated from end-user input."""

    tenant_name: str = Field(max_length=100)
    assistant_name: str = Field(default="Assistant", max_length=60)
    tone: str = Field(default="professional and concise", max_length=_MAX_TENANT_FIELD)
    extra_instructions: str = Field(default="", max_length=_MAX_TENANT_FIELD)


class LayerInfo(BaseModel):
    id: str
    version: str
    content_hash: str


class ComposedPrompt(BaseModel):
    text: str
    layers: list[LayerInfo]
    content_hash: str

    def trace_attributes(self) -> dict[str, str]:
        """Prompt id, version and content hash recorded on every trace."""
        return {
            "prompt.ids": ",".join(layer.id for layer in self.layers),
            "prompt.versions": ",".join(layer.version for layer in self.layers),
            "prompt.hash": self.content_hash,
        }


def _env() -> SandboxedEnvironment:
    return SandboxedEnvironment(
        autoescape=False, undefined=StrictUndefined, keep_trailing_newline=False
    )


def render_template(prompt: PromptFile, variables: dict[str, Any]) -> str:
    template = _env().from_string(prompt.body)
    return template.render(**variables).strip()


def compose_system_prompt(
    store: PromptStore,
    tenant: TenantPromptConfig,
    task_prompt_id: str,
    *,
    tenant_prompt_id: str = TENANT_PROMPT_ID,
    task_variables: dict[str, Any] | None = None,
) -> ComposedPrompt:
    platform = store.get(PLATFORM_POLICY_ID)
    tenant_prompt = store.get(tenant_prompt_id)
    task = store.get(task_prompt_id)

    parts = [
        render_template(platform, {}),
        render_template(tenant_prompt, tenant.model_dump()),
        render_template(task, task_variables or {}),
    ]
    for part in parts[1:]:
        # A tenant or task layer may not smuggle in the untrusted-context delimiter.
        if OPEN_TAG in part or CLOSE_TAG in part:
            raise ValueError("system layers must not contain untrusted_context delimiters")
    text = "\n\n".join(parts)
    layers = [
        LayerInfo(id=p.meta.id, version=p.meta.version, content_hash=p.content_hash)
        for p in (platform, tenant_prompt, task)
    ]
    return ComposedPrompt(
        text=text,
        layers=layers,
        content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


_ATTR_UNSAFE = re.compile(r"[^\w ./:>#()-]")


def _attr(value: str) -> str:
    """Attribute values come from file names and other untrusted metadata: no quotes or angle
    brackets can survive, so an attribute can never close the tag or open another."""
    return _ATTR_UNSAFE.sub("_", value)[:200]


def wrap_untrusted(kind: str, text: str, *, source: str = "") -> str:
    """Delimit untrusted text. Delimiter look-alikes inside the text are neutralized."""
    safe = text.replace(CLOSE_TAG, "[/untrusted_context]").replace(OPEN_TAG, "[untrusted_context")
    attr = f' kind="{_attr(kind)}"' + (f' source="{_attr(source)}"' if source else "")
    return f"{OPEN_TAG}{attr}>\n{safe}\n{CLOSE_TAG}"


def build_messages(
    composed: ComposedPrompt,
    history: Sequence[Message],
    user_text: str,
    *,
    untrusted: Sequence[str] = (),
) -> list[Message]:
    """System layer first; untrusted context and user text only ever in non-system messages."""
    messages = [Message(role="system", content=composed.text)]
    messages.extend(m for m in history if m.role != "system")
    if untrusted:
        messages.append(Message(role="user", content="\n\n".join(untrusted)))
    messages.append(Message(role="user", content=user_text))
    return messages
