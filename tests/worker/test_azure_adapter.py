"""AzureOpenAIModel against a fake Responses client: tool loop, routing, errors."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import openai
import pytest
from pydantic import SecretStr

from rr_common.settings import Settings
from rr_domain.ports import ModelError
from rr_worker.agent.adapters import AzureOpenAIModel, ModelRequest, Pricing, build_model
from rr_worker.agent.agent import run_agent
from rr_worker.agent.hardness import hard_reasons
from rr_worker.agent.tools import ToolBox
from tests.worker.helpers import collected_for

GOOD = "fixtures/revision_regression_01/model_outputs/investigator_v1.json"


def _good_text() -> str:
    data = json.load(open(GOOD))  # noqa: SIM115
    return str(data["text"])


@dataclass
class Item:
    type: str
    name: str = ""
    arguments: str = ""
    call_id: str = ""

    def model_dump(self, exclude_none: bool = False) -> dict[str, Any]:
        return {
            "type": self.type,
            "name": self.name,
            "arguments": self.arguments,
            "call_id": self.call_id,
        }


@dataclass
class Usage:
    input_tokens: int = 1000
    output_tokens: int = 200


@dataclass
class Response:
    output: list[Item]
    output_text: str = ""
    usage: Usage = field(default_factory=Usage)


class FakeResponses:
    def __init__(self, replies: list[Response | Exception]):
        self.replies = replies
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Response:
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeClient:
    def __init__(self, replies: list[Response | Exception]):
        self.responses = FakeResponses(replies)


def settings(**kw: Any) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        model="azure_openai",
        azure_openai_api_key=SecretStr("test-key"),
        azure_openai_base_url="https://example.services.ai.azure.com/openai/v1",
        **kw,
    )


def answer(text: str) -> Response:
    return Response(output=[Item("message")], output_text=text)


async def _request(fixture: str = "revision_regression_01", **kw: Any) -> ModelRequest:
    c = await collected_for(fixture)
    return ModelRequest("system", "user", ToolBox(c), **kw)


async def test_clear_case_uses_luna_with_low_effort_and_one_call() -> None:
    client = FakeClient([answer(_good_text())])
    model = AzureOpenAIModel(settings(), client=client)
    result = await model.run(await _request())
    call = client.responses.calls[0]
    assert call["model"] == "gpt-5.6-luna"
    assert call["reasoning"] == {"effort": "low"}
    assert call["max_output_tokens"] == 3000
    assert call["text"]["format"]["type"] == "json_schema"
    assert call["tool_choice"] == "auto"
    assert "api-version" not in json.dumps(call, default=str)
    assert result.model_id == "gpt-5.6-luna"
    assert result.usage.cost_usd == pytest.approx(1000 / 1e6 * 0.20 + 200 / 1e6 * 1.20)


async def test_hard_case_uses_sol() -> None:
    client = FakeClient([answer(_good_text())])
    model = AzureOpenAIModel(settings(), client=client)
    result = await model.run(await _request(hard=True))
    call = client.responses.calls[0]
    assert (call["model"], call["reasoning"]["effort"]) == ("gpt-5.6-sol", "medium")
    assert result.model_id == "gpt-5.6-sol"
    assert result.usage.cost_usd == 0.0  # sol price not configured


async def test_tool_calls_are_run_and_fed_back_then_tools_are_closed() -> None:
    call = Item(
        "function_call", name="get_revision_history", arguments='{"lookback": "1h"}', call_id="c1"
    )
    client = FakeClient(
        [
            Response(output=[Item("reasoning"), call]),
            Response(
                output=[
                    Item(
                        "function_call",
                        name="lookup_runbook",
                        arguments='{"symptom": "5xx_spike"}',
                        call_id="c2",
                    )
                ]
            ),
            answer(_good_text()),
        ]
    )
    model = AzureOpenAIModel(settings(), client=client)
    result = await model.run(await _request())
    calls = client.responses.calls
    assert len(calls) == 3
    assert [c["tool_choice"] for c in calls] == ["auto", "auto", "none"]
    fed = [
        i
        for i in calls[1]["input"]
        if isinstance(i, dict) and i.get("type") == "function_call_output"
    ]
    assert fed and fed[0]["call_id"] == "c1"
    assert [c["name"] for c in result.tool_calls] == ["get_revision_history", "lookup_runbook"]
    assert result.usage.input_tokens == 3000


async def test_repair_sends_feedback_without_tools() -> None:
    client = FakeClient([answer(_good_text())])
    model = AzureOpenAIModel(settings(), client=client)
    await model.run(await _request(repair_feedback="- bad id", previous_output="{}", hard=True))
    call = client.responses.calls[0]
    assert "tools" not in call
    assert call["input"][-1]["content"].startswith("Your report failed validation")


async def test_api_errors_become_model_errors_without_the_payload() -> None:
    req = httpx.Request("POST", "https://example/openai/v1/responses")
    err = openai.APIStatusError("boom", response=httpx.Response(503, request=req), body=None)
    model = AzureOpenAIModel(settings(), client=FakeClient([err]))
    with pytest.raises(ModelError, match="HTTP 503") as info:
        await model.run(await _request())
    assert "user" not in str(info.value)


async def test_missing_credentials_is_a_model_error() -> None:
    model = AzureOpenAIModel(Settings(_env_file=None, model="azure_openai"))  # type: ignore[call-arg]
    with pytest.raises(ModelError, match="AZURE_OPENAI_API_KEY"):
        await model.run(await _request())


async def test_no_hard_deployment_means_luna_only() -> None:
    client = FakeClient([answer(_good_text())])
    model = AzureOpenAIModel(settings(azure_openai_deployment_hard=None), client=client)
    await model.run(await _request(hard=True))
    assert client.responses.calls[0]["model"] == "gpt-5.6-luna"


def test_build_model_picks_azure() -> None:
    assert isinstance(build_model(settings(), Pricing(0, 0)), AzureOpenAIModel)


@pytest.mark.parametrize(
    ("fixture", "hard"),
    [
        ("revision_regression_01", False),
        ("config_change_01", False),
        ("low_traffic_01", True),
        ("missing_telemetry_01", True),
        ("shared_dependency_02", True),  # full shift: no previous traffic to compare
    ],
)
async def test_hardness(fixture: str, hard: bool) -> None:
    c = await collected_for(fixture)
    assert bool(hard_reasons(c.features)) is hard, hard_reasons(c.features)


async def test_agent_sends_clear_case_to_luna_and_repair_to_sol() -> None:
    client = FakeClient([answer('{"outcome": "nope"}'), answer(_good_text())])
    model = AzureOpenAIModel(settings(), client=client)
    c = await collected_for("revision_regression_01")
    outcome = await run_agent(model, "system", c, None)
    assert [call["model"] for call in client.responses.calls] == ["gpt-5.6-luna", "gpt-5.6-sol"]
    assert outcome.source == "model_repaired"
    assert outcome.model_id == "gpt-5.6-luna+gpt-5.6-sol"
