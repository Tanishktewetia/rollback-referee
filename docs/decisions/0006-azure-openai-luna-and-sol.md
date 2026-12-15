# 0006: Azure OpenAI as the live model, with luna by default and sol for hard cases

**Context.** The Gemini key was free tier (20 requests per model per day), which can't
run a repeated 30-bundle eval. A paid Azure AI Foundry OpenAI resource is available,
with two GPT-5.6 deployments: luna (cheap, fast) and sol (stronger, pricier). The more
expensive astra models are out of scope on cost.

**Decision.**
- `MODEL=azure_openai` calls the deployment through the standard OpenAI SDK against the
  resource's v1 endpoint (`https://<resource>.services.ai.azure.com/openai/v1`), using
  the Responses API with the deployment name as `model`. There is no `AzureOpenAI` class
  and no `api-version` parameter.
- Clear cases go to `gpt-5.6-luna` with reasoning effort `low` and a 3000-token output cap.
- Hard cases go to `gpt-5.6-sol` with effort `medium` and a 6000-token cap
  (`rr_worker/agent/hardness.py`). A case is hard when a telemetry read failed or
  metrics have gaps, when there is no previous revision or it served under 50 requests,
  or when errors rose on every revision right after a deploy. A report that fails
  validation is also repaired on sol.
- One request shape covers the tool loop and the answer: function tools plus a
  `json_schema` text format. The last turn sets `tool_choice="none"`.
- The deployment that produced each report is stored on the investigation
  (`gpt-5.6-luna`, `gpt-5.6-sol`, or `gpt-5.6-luna+gpt-5.6-sol` after a repair).
- Gemini stays as `MODEL=gemini`, an alternative behind the same interface.

**Consequences.** Model choice is a property of the evidence, decided in code before the
call, so it's reproducible and testable. Sol's per-token price wasn't published when
this was written; set `AZURE_PRICE_*_HARD` or sol calls are recorded with cost 0 (token
counts are always stored).
