"""Model adapters behind one interface.

- ``GeminiModel`` calls Gemini through google-genai: Vertex AI with the worker's
  service account in production, or a Developer API key locally. It runs a manual tool
  loop so the budget (8 tool calls, 2 tool turns, 60 s) is enforced here, then makes
  one final call that must return JSON matching ``InvestigationReport``.
- ``ReplayModel`` returns a recorded response from the fixture bundle, so CI and the
  default eval run offline and give the same output every time.

Why not Google ADK: an ADK ``LlmAgent`` with an ``output_schema`` can't also use tools,
and its runner owns sessions and retries that Postgres already owns here. See
docs/decisions/0004-google-genai-instead-of-adk.md.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from rr_common.settings import Settings
from rr_domain.ports import ModelError, ModelResult, ModelUsage
from rr_domain.schemas import InvestigationReport
from rr_worker.agent.tools import ToolBox

MAX_TOOL_TURNS = 2


@dataclass(frozen=True)
class Pricing:
    """USD per 1M tokens. Thinking tokens bill as output."""

    input_per_m: float
    output_per_m: float

    def cost(self, usage: ModelUsage) -> float:
        return round(
            usage.input_tokens / 1e6 * self.input_per_m
            + usage.output_tokens / 1e6 * self.output_per_m,
            6,
        )


@dataclass(frozen=True)
class ModelRequest:
    system: str
    user: str
    tools: ToolBox
    fixture: str | None = None
    repair_feedback: str | None = None
    previous_output: str | None = None


class InvestigatorModel(Protocol):
    model_id: str

    async def run(self, request: ModelRequest) -> ModelResult: ...


def report_json_schema() -> dict[str, Any]:
    """InvestigationReport as plain JSON Schema, with $defs inlined for Gemini."""
    schema = InvestigationReport.model_json_schema()
    defs = schema.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(defs[node["$ref"].split("/")[-1]])
            return {k: resolve(v) for k, v in node.items() if k not in ("title", "default")}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    resolved: dict[str, Any] = resolve(schema)
    return resolved


# ---------------------------------------------------------------- replay


class ReplayModel:
    """Recorded outputs from ``fixtures/<name>/model_outputs/<prompt_version>.json``."""

    def __init__(self, fixtures_dir: str | Path, prompt_version: str):
        self.fixtures_dir = Path(fixtures_dir)
        self.prompt_version = prompt_version
        self.model_id = "replay"

    async def run(self, request: ModelRequest) -> ModelResult:
        if not request.fixture:
            raise ModelError("MODEL=replay needs a fixture-backed incident")
        path = self.fixtures_dir / request.fixture / "model_outputs" / f"{self.prompt_version}.json"
        if not path.exists():
            raise ModelError(f"no recorded output at {path}")
        data = json.loads(path.read_text())
        text = data.get("repair_text") if request.repair_feedback else data.get("text")
        if text is None:
            raise ModelError(
                f"{path} has no {'repair_text' if request.repair_feedback else 'text'}"
            )
        # Replay the recorded tool calls so the tool log and budget look like the live run.
        for call in data.get("tool_calls", []):
            request.tools.call(call["name"], call.get("args", {}))
        usage = data.get("usage", {})
        return ModelResult(
            text=text,
            model_id=f"replay:{data.get('model_id', 'unknown')}",
            usage=ModelUsage(
                input_tokens=int(usage.get("input_tokens", 0)),
                output_tokens=int(usage.get("output_tokens", 0)),
                cost_usd=float(usage.get("cost_usd", 0.0)),
            ),
            tool_calls=list(request.tools.calls),
        )


# ---------------------------------------------------------------- gemini


class GeminiModel:
    def __init__(self, settings: Settings, pricing: Pricing, client: Any | None = None):
        self.model_id = settings.gemini_model_id
        self.pricing = pricing
        self._settings = settings
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            from google import genai

            s = self._settings
            if s.google_genai_use_vertexai:
                self._client = genai.Client(
                    vertexai=True, project=s.google_cloud_project, location=s.google_cloud_location
                )
            else:
                if s.gemini_api_key is None:
                    raise ModelError("MODEL=gemini without Vertex needs GEMINI_API_KEY")
                self._client = genai.Client(
                    api_key=s.gemini_api_key.get_secret_value(), vertexai=False
                )
        return self._client

    async def run(self, request: ModelRequest) -> ModelResult:
        budget = self._settings.model_timeout_s
        try:
            async with asyncio.timeout(budget):
                return await self._run(request)
        except TimeoutError as exc:
            raise ModelError(f"model call exceeded {budget:.0f}s") from exc

    async def _run(self, request: ModelRequest) -> ModelResult:
        from google.genai import errors as genai_errors
        from google.genai import types

        client = self._get_client()
        usage = ModelUsage()
        contents: list[Any] = [
            types.Content(role="user", parts=[types.Part.from_text(text=request.user)])
        ]
        if request.previous_output and request.repair_feedback:
            contents += [
                types.Content(
                    role="model", parts=[types.Part.from_text(text=request.previous_output)]
                ),
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_text(
                            text="Your report failed validation:\n"
                            + request.repair_feedback
                            + "\nReturn a corrected report. Cite only IDs and numbers "
                            "that are in the evidence."
                        )
                    ],
                ),
            ]
        else:
            tools = [
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=s["name"],
                            description=s["description"],
                            parameters_json_schema=s["parameters"],
                        )
                        for s in request.tools.specs()
                    ]
                )
            ]
            config = types.GenerateContentConfig(
                system_instruction=request.system,
                tools=tools,
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                thinking_config=self._thinking(types),
                temperature=0.2,
            )
            for _turn in range(MAX_TOOL_TURNS):
                response = await self._generate(client, contents, config, usage, genai_errors)
                calls = response.function_calls or []
                if not calls:
                    # The model answered without tools. If that answer is already JSON,
                    # use it and skip the second call; validation checks it either way.
                    text = _json_or_none(response.text)
                    if text is not None:
                        usage.cost_usd = self.pricing.cost(usage)
                        return ModelResult(
                            text=text,
                            model_id=self.model_id,
                            usage=usage,
                            tool_calls=list(request.tools.calls),
                        )
                    break
                if request.tools.remaining <= 0:
                    break
                contents.append(response.candidates[0].content)
                parts = []
                for call in calls:
                    result = request.tools.call(call.name or "", dict(call.args or {}))
                    parts.append(
                        types.Part.from_function_response(name=call.name or "", response=result)
                    )
                contents.append(types.Content(role="user", parts=parts))
            contents.append(
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text="Now return the report as JSON.")],
                )
            )

        final_config = types.GenerateContentConfig(
            system_instruction=request.system,
            response_mime_type="application/json",
            response_json_schema=report_json_schema(),
            thinking_config=self._thinking(types),
            temperature=0.2,
        )
        response = await self._generate(client, contents, final_config, usage, genai_errors)
        text = response.text or ""
        usage.cost_usd = self.pricing.cost(usage)
        return ModelResult(
            text=text, model_id=self.model_id, usage=usage, tool_calls=list(request.tools.calls)
        )

    def _thinking(self, types: Any) -> Any:
        return types.ThinkingConfig(thinking_level=self._settings.gemini_thinking_level)

    async def _generate(
        self, client: Any, contents: list[Any], config: Any, usage: ModelUsage, errors: Any
    ) -> Any:
        last: Exception | None = None
        for attempt in range(3):
            try:
                response = await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=self.model_id, contents=contents, config=config
                    ),
                    self._settings.model_call_timeout_s,
                )
                meta = response.usage_metadata
                if meta is not None:
                    usage.input_tokens += meta.prompt_token_count or 0
                    usage.output_tokens += (meta.candidates_token_count or 0) + (
                        meta.thoughts_token_count or 0
                    )
                return response
            except TimeoutError as exc:
                last = exc  # a slow call is usually queued; a fresh one often lands fast
                continue
            except errors.APIError as exc:
                last = exc
                if getattr(exc, "code", 0) in (429, 500, 503) and attempt < 2:
                    await asyncio.sleep(2 * (attempt + 1))
                    continue
                break
        raise ModelError(f"gemini call failed: {last}")


def _json_or_none(text: str | None) -> str | None:
    if not text:
        return None
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[1] if "\n" in body else ""
        body = body.rsplit("```", 1)[0]
    try:
        json.loads(body)
    except json.JSONDecodeError:
        return None
    return body.strip()


def build_model(settings: Settings, pricing: Pricing) -> InvestigatorModel:
    if settings.model == "gemini":
        return GeminiModel(settings, pricing)
    return ReplayModel(settings.fixtures_dir, settings.prompt_version)


def now_ms() -> int:
    return int(time.monotonic() * 1000)
