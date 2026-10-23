"""FastAPI application factory."""

from __future__ import annotations

from fastapi import FastAPI

from aiplatform.api.chat import router as chat_router
from aiplatform.api.context import Authenticator, DevHeaderAuthenticator, RejectAllAuthenticator
from aiplatform.config import Settings, get_settings
from aiplatform.gateway import build_llm_client
from aiplatform.gateway.base import LLMClient
from aiplatform.prompts.loader import PromptStore
from aiplatform.prompts.tenants import StaticTenantConfigProvider, TenantConfigProvider


def create_app(
    settings: Settings | None = None,
    *,
    llm: LLMClient | None = None,
    authenticator: Authenticator | None = None,
    tenant_configs: TenantConfigProvider | None = None,
) -> FastAPI:
    """Build the app. Bad configuration raises here, so the process fails fast at startup."""
    settings = settings or get_settings()
    app = FastAPI(title="aiplatform", version="0.1.0")
    app.state.settings = settings
    app.state.llm = llm or build_llm_client(settings)
    app.state.prompt_store = PromptStore(settings.prompts_dir)
    app.state.tenant_configs = tenant_configs or StaticTenantConfigProvider()
    if authenticator is None:
        authenticator = (
            RejectAllAuthenticator()
            if settings.env == "prod"
            else DevHeaderAuthenticator(env=settings.env)
        )
    app.state.authenticator = authenticator

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        return {"status": "ready"}

    app.include_router(chat_router)
    return app
