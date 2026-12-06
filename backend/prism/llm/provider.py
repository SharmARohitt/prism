"""LLM provider abstraction.

Provides a unified interface for generating structured, constrained output
from language models. Supports multiple providers:

- Ollama (local, preferred)
- OpenAI-compatible APIs (secondary fallback)
- Deterministic analysis (always-available fallback)

Key design principles:
- Never send credentials or secrets in prompts.
- Use constrained/structured JSON output where supported.
- Validate output against Pydantic schemas.
- Retry safely on malformed output — never silently accept bad output.
- Make the model configurable via environment variables.
- Always prefer local providers over external APIs for cost/latency.
- Implement rate limiting and cost controls.
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from prism.config import get_settings
from prism.logging_config import get_logger

logger = get_logger("prism.llm")
_AVAILABILITY_CACHE_SECONDS = 30.0
_availability_cache: dict[tuple[str, str], tuple[float, bool]] = {}


@dataclass
class LLMResponse:
    text: str
    model: str
    success: bool
    error: str | None = None
    raw: dict[str, Any] | None = None
    tokens_input: int = 0
    tokens_output: int = 0


class LLMProvider(ABC):
    """Abstract LLM provider interface."""

    @property
    @abstractmethod
    def model_name(self) -> str: ...

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Canonical provider identifier (e.g., 'ollama', 'openai')."""
        ...

    @abstractmethod
    async def is_available(self) -> bool:
        """Check if the LLM provider is reachable and healthy."""
        ...

    @abstractmethod
    async def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        temperature: float = 0.1,
        response_schema: dict[str, Any] | None = None,
    ) -> LLMResponse:
        """Generate a text completion."""
        ...

    async def generate_json(
        self,
        prompt: str,
        system_prompt: str = "",
        temperature: float = 0.1,
        schema: type[BaseModel] | None = None,
        max_retries: int = 2,
    ) -> tuple[dict[str, Any] | None, LLMResponse]:
        """
        Generate a structured JSON response with validation and retry.

        Returns (parsed_json | None, response).
        If parsing fails after max_retries, returns (None, response) with
        success=False — never silently accepts malformed output.
        """
        json_instruction = "\n\nRespond with a valid JSON object only. No markdown, no code fences, no commentary."

        if schema:
            schema_str = json.dumps(schema.model_json_schema(), indent=2)
            json_instruction += f"\n\nThe JSON must conform to this schema:\n{schema_str}"

        last_response: LLMResponse | None = None
        last_error: str | None = None
        for attempt in range(max_retries + 1):
            full_prompt = prompt + json_instruction
            if attempt > 0:
                full_prompt += (
                    "\n\nPrevious attempt produced invalid JSON or did not match the schema. "
                    "Please return a valid JSON object that conforms to the schema."
                )

            response = await self.generate(
                full_prompt,
                system_prompt,
                temperature,
                response_schema=schema.model_json_schema() if schema else None,
            )
            last_response = response

            if not response.success:
                last_error = response.error or "LLM generation failed"
                logger.warning("llm_generation_failed", attempt=attempt, error=last_error)
                continue

            # Try to parse JSON
            text = response.text.strip()
            # Strip markdown code fences if present
            if text.startswith("```"):
                lines = text.split("\n")
                # Remove first and last lines (fences)
                lines = [l for l in lines if not l.strip().startswith("```")]
                text = "\n".join(lines).strip()

            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as je:
                last_error = f"JSON parse failed: {je}"
                logger.warning("json_parse_failed", attempt=attempt, error=str(je), text_preview=text[:200])
                continue

            if not isinstance(parsed, dict):
                last_error = "JSON output must be an object"
                logger.warning("json_object_validation_failed", attempt=attempt)
                continue

            # Validate against schema if provided. Never return parsed but
            # unvalidated output after the final attempt.
            if schema:
                try:
                    parsed = schema.model_validate(parsed).model_dump()
                except ValidationError as ve:
                    last_error = f"JSON schema validation failed: {ve}"
                    logger.warning("json_schema_validation_failed", attempt=attempt, error=str(ve))
                    continue
            return parsed, response

        # All retries exhausted. A syntactically valid response can still be a
        # failed generation if its JSON or schema was invalid.
        if last_response is None:
            last_response = LLMResponse(text="", model=self.model_name, success=False)
        if last_response.success:
            last_response.success = False
            last_response.error = last_error or "No valid JSON response generated"
        return None, last_response


class OllamaProvider(LLMProvider):
    """Ollama local LLM provider."""

    def __init__(self, base_url: str | None = None, model: str | None = None):
        settings = get_settings()
        self._base_url = base_url or settings.ollama_base_url
        self._model = model or settings.ollama_model
        self._context_tokens = settings.ollama_context_tokens
        self._max_output_tokens = settings.ollama_max_output_tokens
        self._request_timeout = settings.ollama_request_timeout_seconds
        self._structured_outputs = settings.ollama_structured_outputs

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def provider_name(self) -> str:
        return "ollama"

    def _is_installed(self, models: list[str]) -> bool:
        """Whether the configured model is present locally.

        An exact name wins. A name without a tag ("llama3.1") matches any tag,
        but a tagged name ("llama3.1:8b") never matches a different tag — the
        site must not advertise a model that was not the one pulled.
        """
        wanted = self._model.strip()
        if any(wanted == name for name in models):
            return True
        if ":" not in wanted:
            return any(name.split(":")[0] == wanted for name in models)
        return False

    async def is_available(self) -> bool:
        """Check if Ollama is running and the model is available."""
        cache_key = (self._base_url, self._model)
        checked_at = time.monotonic()
        cached = _availability_cache.get(cache_key)
        if cached and checked_at - cached[0] < _AVAILABILITY_CACHE_SECONDS:
            return cached[1]

        available = False
        try:
            async with httpx.AsyncClient(timeout=1.0, trust_env=False) as client:
                resp = await client.get(f"{self._base_url}/api/tags")
                if resp.status_code == 200:
                    data = resp.json()
                    models = [m.get("name", "") for m in data.get("models", [])]
                    available = self._is_installed(models)
                    if not available:
                        logger.warning(
                            "ollama_model_not_installed",
                            model=self._model,
                            available_models=models,
                            hint=f"run: ollama pull {self._model}",
                        )
        except Exception as e:
            logger.debug("ollama_availability_check_failed", error=str(e))
        finally:
            _availability_cache[cache_key] = (checked_at, available)
        return available

    async def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        temperature: float = 0.1,
        response_schema: dict[str, Any] | None = None,
    ) -> LLMResponse:
        """Generate a completion via Ollama's /api/generate endpoint."""
        try:
            payload = {
                "model": self._model,
                "prompt": prompt,
                "system": system_prompt or "You are a security-focused code analysis assistant. "
                "You analyze code changes and explain their security impact in clear, evidence-backed terms. "
                "You never claim something is safe without evidence. You distinguish confirmed findings, "
                "hypotheses, and missing evidence.",
                "stream": False,
                "options": {
                    "temperature": temperature,
                    "num_predict": self._max_output_tokens,
                    "num_ctx": self._context_tokens,
                },
            }
            if self._structured_outputs and response_schema is not None:
                payload["format"] = response_schema

            async with httpx.AsyncClient(timeout=self._request_timeout) as client:
                resp = await client.post(f"{self._base_url}/api/generate", json=payload)
                resp.raise_for_status()
                data = resp.json()

                return LLMResponse(
                    text=data.get("response", ""),
                    model=data.get("model", self._model),
                    success=True,
                    raw=data,
                    tokens_input=data.get("prompt_eval_count", 0),
                    tokens_output=data.get("eval_count", 0),
                )
        except httpx.ConnectError as e:
            msg = f"Cannot connect to Ollama at {self._base_url}: {e}"
            logger.warning("ollama_connection_error", error=msg)
            return LLMResponse(text="", model=self._model, success=False, error=msg)
        except httpx.TimeoutException as e:
            msg = f"Ollama request timed out after {self._request_timeout}s: {e}"
            logger.warning("ollama_timeout_error", error=msg)
            return LLMResponse(text="", model=self._model, success=False, error=msg)
        except Exception as e:
            msg = str(e)
            logger.error("ollama_generation_error", error=msg)
            return LLMResponse(text="", model=self._model, success=False, error=msg)


class OpenAICompatibleProvider(LLMProvider):
    """OpenAI-compatible API provider (OpenAI, Azure, local endpoints, etc.)."""

    def __init__(self, base_url: str | None = None, api_key: str | None = None, model: str | None = None):
        settings = get_settings()
        self._base_url = (base_url or settings.openai_base_url).rstrip("/")
        self._api_key = api_key or settings.openai_api_key
        self._model = model or settings.openai_model
        self._context_tokens = settings.openai_context_tokens
        self._max_output_tokens = settings.openai_max_output_tokens
        self._request_timeout = settings.openai_request_timeout_seconds
        self._temperature = settings.openai_temperature

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def provider_name(self) -> str:
        return "openai"

    async def is_available(self) -> bool:
        """Check if the OpenAI API is reachable and authenticated."""
        if not self._base_url or not self._api_key:
            logger.debug("openai_not_configured", base_url=bool(self._base_url), has_api_key=bool(self._api_key))
            return False

        cache_key = (self._base_url, self._model)
        checked_at = time.monotonic()
        cached = _availability_cache.get(cache_key)
        if cached and checked_at - cached[0] < _AVAILABILITY_CACHE_SECONDS:
            return cached[1]

        available = False
        try:
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                # Try a lightweight request to list models (most OpenAI-compatible APIs support this)
                resp = await client.get(
                    f"{self._base_url}/models",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                )
                available = resp.status_code == 200
        except Exception as e:
            logger.debug("openai_availability_check_failed", error=str(e))
        finally:
            _availability_cache[cache_key] = (checked_at, available)
        return available

    async def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        temperature: float | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> LLMResponse:
        """Generate a completion via OpenAI-compatible API."""
        if not self._api_key:
            return LLMResponse(text="", model=self._model, success=False, error="OpenAI API key not configured")

        try:
            payload = {
                "model": self._model,
                "messages": [
                    {
                        "role": "system",
                        "content": system_prompt or "You are a security-focused code analysis assistant. "
                        "Analyze code changes clearly and evidence-backed.",
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": temperature if temperature is not None else self._temperature,
                "max_tokens": self._max_output_tokens,
            }

            # OpenAI vision models don't support response_format yet, skip for now
            # if response_schema is not None:
            #     payload["response_format"] = {"type": "json_schema", "json_schema": response_schema}

            async with httpx.AsyncClient(timeout=self._request_timeout) as client:
                resp = await client.post(
                    f"{self._base_url}/chat/completions",
                    json=payload,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                )

                if resp.status_code == 429:
                    return LLMResponse(
                        text="",
                        model=self._model,
                        success=False,
                        error="Rate limited (HTTP 429)",
                        raw={"status_code": 429},
                    )

                resp.raise_for_status()
                data = resp.json()

                content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
                usage = data.get("usage", {})

                return LLMResponse(
                    text=content,
                    model=data.get("model", self._model),
                    success=True,
                    raw=data,
                    tokens_input=usage.get("prompt_tokens", 0),
                    tokens_output=usage.get("completion_tokens", 0),
                )
        except httpx.ConnectError as e:
            msg = f"Cannot connect to OpenAI API at {self._base_url}: {e}"
            logger.warning("openai_connection_error", error=msg)
            return LLMResponse(text="", model=self._model, success=False, error=msg)
        except httpx.TimeoutException as e:
            msg = f"OpenAI API request timed out after {self._request_timeout}s: {e}"
            logger.warning("openai_timeout_error", error=msg)
            return LLMResponse(text="", model=self._model, success=False, error=msg)
        except Exception as e:
            msg = str(e)
            logger.error("openai_generation_error", error=msg)
            return LLMResponse(text="", model=self._model, success=False, error=msg)


class StubProvider(LLMProvider):
    """Fallback provider that returns structured responses without an LLM.

    Used when Ollama is not available. Produces honest, clearly-labelled
    deterministic analysis based on the evidence gathered — no fake LLM output.
    """

    @property
    def model_name(self) -> str:
        return "stub-analyzer"

    @property
    def provider_name(self) -> str:
        return "stub"

    async def is_available(self) -> bool:
        return True

    async def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        temperature: float = 0.1,
        response_schema: dict[str, Any] | None = None,
    ) -> LLMResponse:
        return LLMResponse(
            text="{}",
            model=self.model_name,
            success=True,
            raw={"note": "stub provider — no LLM available"},
        )


@dataclass(frozen=True)
class ProviderSelection:
    provider: LLMProvider
    requested_provider: str
    requested_model: str
    actual_provider: str
    actual_model: str
    llm_available: bool
    fallback_reason: str | None
    generation_status: str

    def to_status_dict(self) -> dict[str, Any]:
        return {
            "requested_provider": self.requested_provider,
            "requested_model": self.requested_model,
            "actual_provider": self.actual_provider,
            "actual_model": self.actual_model,
            "llm_available": self.llm_available,
            "fallback_reason": self.fallback_reason,
            "generation_status": self.generation_status,
        }


def get_provider(provider_name: str = "") -> LLMProvider:
    """Factory that returns a configured LLM provider instance."""
    settings = get_settings()
    
    name = provider_name or settings.llm_provider_priority.split(",")[0]
    name = name.strip().lower()
    
    if name == "openai":
        return OpenAICompatibleProvider()
    elif name == "ollama":
        return OllamaProvider()
    else:
        return StubProvider()


async def resolve_provider_selection() -> ProviderSelection:
    """Resolve the active LLM provider along with honest fallback diagnostics."""
    settings = get_settings()
    
    if not settings.llm_enabled:
        stub = StubProvider()
        return ProviderSelection(
            provider=stub,
            requested_provider="stub",
            requested_model=stub.model_name,
            actual_provider="stub",
            actual_model=stub.model_name,
            llm_available=False,
            fallback_reason="llm_globally_disabled",
            generation_status="deterministic_fallback",
        )
    
    # Try providers in priority order
    priority_list = [p.strip().lower() for p in settings.llm_provider_priority.split(",")]
    
    for provider_name in priority_list:
        if provider_name == "stub":
            continue  # Skip stub in priority, use as final fallback
        
        try:
            provider = get_provider(provider_name)
            if isinstance(provider, StubProvider):
                continue
            
            if await provider.is_available():
                requested_model = (
                    settings.openai_model if provider_name == "openai"
                    else settings.ollama_model if provider_name == "ollama"
                    else provider.model_name
                )
                return ProviderSelection(
                    provider=provider,
                    requested_provider=provider_name,
                    requested_model=requested_model,
                    actual_provider=provider_name,
                    actual_model=provider.model_name,
                    llm_available=True,
                    fallback_reason=None,
                    generation_status="llm",
                )
        except Exception as e:
            logger.warning("provider_availability_check_failed", provider=provider_name, error=str(e))
            continue
    
    # All providers failed or unavailable, use stub
    stub = StubProvider()
    return ProviderSelection(
        provider=stub,
        requested_provider=settings.llm_provider_priority.split(",")[0].strip().lower(),
        requested_model=settings.ollama_model,
        actual_provider="stub",
        actual_model=stub.model_name,
        llm_available=False,
        fallback_reason="all_providers_unavailable",
        generation_status="deterministic_fallback",
    )


async def get_available_provider() -> LLMProvider:
    """Return a provider, falling back to StubProvider if LLM is not available."""
    return (await resolve_provider_selection()).provider
