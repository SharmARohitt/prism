"""Settings and integrations API routes."""

from __future__ import annotations

from fastapi import APIRouter

from prism.config import get_settings
from prism.integrations.scanners import get_scanner_adapters
from prism.integrations.static_analysis import get_static_analysis_adapters
from prism.llm.provider import resolve_provider_selection
from prism.schemas import IntegrationStatus, LlmSettingsResponse, SettingsResponse

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("", response_model=SettingsResponse)
async def get_settings_response():
    """Get current settings: LLM config, integration status, database type."""
    settings = get_settings()
    selection = await resolve_provider_selection()
    provider = selection.provider

    # Get scanner & static analysis adapter integration status
    integrations = []
    for adapter in get_scanner_adapters():
        integrations.append(IntegrationStatus(
            name=adapter.name,
            type="scanner",
            configured=adapter.is_configured,
            status="configured" if adapter.is_configured else "not_configured",
            details={},
        ))

    for sa_adapter in get_static_analysis_adapters():
        avail = sa_adapter.check_availability()
        integrations.append(IntegrationStatus(
            name=avail.tool,
            type="static_analysis",
            configured=avail.configured,
            status=avail.status,
            details={
                "available": avail.available,
                "version": avail.version,
                "reason": avail.reason,
                **avail.details,
            },
        ))

    # Add GitHub integration status
    integrations.append(IntegrationStatus(
        name="github",
        type="git_provider",
        configured=bool(settings.github_webhook_secret and settings.github_webhook_secret != "change-me-to-a-random-secret"),
        status="configured" if settings.github_webhook_secret else "not_configured",
        details={},
    ))

    return SettingsResponse(
        llm=LlmSettingsResponse(
            provider=selection.actual_provider if selection.llm_available else selection.requested_provider,
            model=selection.actual_model if selection.llm_available else selection.requested_model,
            base_url=settings.ollama_base_url,
            is_available=selection.llm_available,
            model_info={
                **({"name": provider.model_name} if selection.llm_available else {}),
                "requested_provider": selection.requested_provider,
                "actual_provider": selection.actual_provider,
                "fallback_reason": selection.fallback_reason,
            },
        ),
        integrations=integrations,
        database_type="sqlite" if settings.is_sqlite else "postgresql",
    )
