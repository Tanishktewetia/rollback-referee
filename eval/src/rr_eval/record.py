"""Record live model outputs into fixture bundles for MODEL=replay.

    uv run --env-file .env python -m rr_eval.record revision_regression_01 shared_dependency_01

Runs collect -> Gemini -> validate (with one repair) for each bundle, at the same
simulated time the eval uses, and writes ``model_outputs/<prompt_version>.json`` with the
raw text(s), tool calls and token usage. Replays are only as honest as these recordings:
they are never edited by hand.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import timedelta
from pathlib import Path

from rr_common.settings import get_settings
from rr_eval.harness import EVAL_T0, INVESTIGATE_AFTER_MIN, SERVICE
from rr_telemetry.fixtures import FixtureTelemetry, list_bundles, load_bundle
from rr_worker.agent.adapters import GeminiModel, Pricing
from rr_worker.agent.agent import run_agent
from rr_worker.evidence import INGESTION_LAG, collect
from rr_worker.runbooks import FileRunbooks


async def record_one(name: str, overwrite: bool) -> str:
    settings = get_settings()
    bundle = load_bundle(settings.fixtures_dir, name)
    out_path = bundle.model_output_path(settings.prompt_version)
    if out_path.exists() and not overwrite:
        return f"{name}: kept existing recording"
    model = GeminiModel(
        settings,
        Pricing(settings.gemini_price_input_per_m, settings.gemini_price_output_per_m),
    )
    now = EVAL_T0 + timedelta(minutes=INVESTIGATE_AFTER_MIN)
    collected = await collect(
        FixtureTelemetry(bundle, EVAL_T0),
        FileRunbooks(settings.runbooks_dir),
        SERVICE,
        t0=EVAL_T0,
        cutoff=now - INGESTION_LAG,
    )
    prompt = (Path(settings.prompts_dir) / f"{settings.prompt_version}.md").read_text()
    outcome = await run_agent(model, prompt, collected, fixture=None)
    record = {
        "model_id": outcome.model_id,
        "prompt_version": settings.prompt_version,
        "text": outcome.raw_outputs[0] if outcome.raw_outputs else None,
        "repair_text": outcome.raw_outputs[1] if len(outcome.raw_outputs) > 1 else None,
        "tool_calls": [{"name": c["name"], "args": c["args"]} for c in outcome.tool_calls],
        "pricing_usd_per_m": {
            "input": settings.gemini_price_input_per_m,
            "output": settings.gemini_price_output_per_m,
        },
        "usage": {
            "input_tokens": outcome.usage.input_tokens,
            "output_tokens": outcome.usage.output_tokens,
            "cost_usd": outcome.usage.cost_usd,
        },
        "live_result": {
            "source": outcome.source,
            "validation_errors": outcome.validation_errors,
            "model_error": outcome.model_error,
            "latency_ms": outcome.latency_ms,
        },
    }
    out_path.parent.mkdir(exist_ok=True)
    out_path.write_text(json.dumps(record, indent=2) + "\n")
    top = outcome.report.top()
    return (
        f"{name}: {outcome.source} outcome={outcome.report.outcome.value} "
        f"top={top.cause.value if top else None} suspect={outcome.report.suspect_revision} "
        f"tools={len(outcome.tool_calls)} tokens={outcome.usage.input_tokens}/"
        f"{outcome.usage.output_tokens} ${outcome.usage.cost_usd:.4f} {outcome.latency_ms}ms"
        + (f" errors={outcome.validation_errors}" if outcome.validation_errors else "")
        + (f" model_error={outcome.model_error}" if outcome.model_error else "")
    )


async def main() -> None:
    parser = argparse.ArgumentParser(prog="rr_eval.record")
    parser.add_argument("fixtures", nargs="*", help="bundle names (default: all)")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    settings = get_settings()
    if settings.model != "gemini":
        settings.model = "gemini"
    names = args.fixtures or list_bundles(settings.fixtures_dir)
    for name in names:
        print(await record_one(name, args.overwrite), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
