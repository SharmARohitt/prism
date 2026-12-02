"""LLM provider abstraction.

Provides a unified interface for generating structured, constrained output
from language models. The default provider is Ollama, but the abstraction
allows adding other providers (OpenAI-compatible, self-hosted, etc.).

Key design principles:
- Never send credentials or secrets in prompts.
- Use constrained/structured JSON output where supported.
- Validate output against Pydantic schemas.
- Retry safely on malformed output — never silently accept bad output.
- Make the model configurable via environment variables.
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


class LLMProvider(ABC):
    """Abstract LLM provider interface."""

    @property
    @abstractmethod
    def model_name(self) -> str: ...

    @abstractmethod
    async def is_available(self) -> bool:
        """Check if the LLM provider is reachable."""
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
                        # Ollama is reachable but the configured model is not pulled.
                        # Reporting "available" here would tell the site the model is
                        # connected while every request would fail and quietly fall
                        # back to the deterministic wording.
                        logger.warning(
                            "ollama_model_not_installed",
                            model=self._model,
                            available_models=models,
                            hint=f"run: ollama pull {self._model}",
                        )
        except Exception as e:
            logger.info("ollama_not_available", error=str(e))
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
                )
        except httpx.ConnectError as e:
            return LLMResponse(text="", model=self._model, success=False, error=f"Cannot connect to Ollama at {self._base_url}: {e}")
        except httpx.TimeoutException as e:
            return LLMResponse(text="", model=self._model, success=False, error=f"Ollama request timed out: {e}")
        except Exception as e:
            return LLMResponse(text="", model=self._model, success=False, error=str(e))


class StubProvider(LLMProvider):
    """Fallback provider that returns structured responses without an LLM.

    Used when Ollama is not available. Produces honest, clearly-labelled
    deterministic analysis based on the evidence gathered — no fake LLM output.
    """

    @property
    def model_name(self) -> str:
        return "stub-analyzer"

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


def get_provider() -> LLMProvider:
    """Factory that returns the configured LLM provider."""
    settings = get_settings()
    if settings.llm_provider == "ollama":
        return OllamaProvider()
    return StubProvider()


async def get_available_provider() -> LLMProvider:
    """Return a provider, falling back to StubProvider if LLM is not available."""
    provider = get_provider()
    if await provider.is_available():
        return provider
    logger.info("llm_not_available_using_stub", requested_model=provider.model_name)
    return StubProvider()
