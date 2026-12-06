"""Focused tests for fail-closed structured LLM output handling."""

import pytest
from pydantic import BaseModel

from prism.llm.provider import LLMProvider, LLMResponse, StubProvider


class _Answer(BaseModel):
    answer: int


class _ScriptedProvider(LLMProvider):
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.prompts = []

    @property
    def model_name(self):
        return "scripted-test"

    @property
    def provider_name(self):
        return "scripted-test"

    async def is_available(self):
        return True

    async def generate(self, prompt, system_prompt="", temperature=0.1, response_schema=None):
        self.prompts.append(prompt)
        return LLMResponse(
            text=self.outputs.pop(0),
            model=self.model_name,
            success=True,
        )


def test_stub_provider_has_canonical_provider_name():
    assert StubProvider().provider_name == "stub"


@pytest.mark.asyncio
async def test_generate_json_fails_closed_after_final_schema_validation_failure():
    provider = _ScriptedProvider([
        '{"answer":"not-an-int"}',
        '{"answer":"still-not-an-int"}',
    ])

    parsed, response = await provider.generate_json(
        "Return an answer",
        schema=_Answer,
        max_retries=1,
    )

    assert parsed is None
    assert response.success is False
    assert "schema validation failed" in response.error
    assert len(provider.prompts) == 2
    assert "Previous attempt produced invalid JSON" in provider.prompts[1]


@pytest.mark.asyncio
async def test_generate_json_returns_schema_validated_output_after_retry():
    provider = _ScriptedProvider([
        '{"answer":"not-an-int"}',
        '{"answer":"7","ignored":"extra"}',
    ])

    parsed, response = await provider.generate_json(
        "Return an answer",
        schema=_Answer,
        max_retries=1,
    )

    assert parsed == {"answer": 7}
    assert response.success is True
    assert len(provider.prompts) == 2


@pytest.mark.asyncio
async def test_generate_json_rejects_non_object_json():
    provider = _ScriptedProvider(['[{"answer":1}]'])

    parsed, response = await provider.generate_json(
        "Return an answer",
        schema=_Answer,
        max_retries=0,
    )

    assert parsed is None
    assert response.success is False
    assert response.error == "JSON output must be an object"
