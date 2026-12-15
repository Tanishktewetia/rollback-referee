# 0005: Model pin, thinking level and the latency budget

**Context.** The plan budgeted 60 s per investigation for a Gemini Flash model. Measured
on 2026-12-16 with a Developer API key:

- `gemini-2.5-flash` is retired for new keys (404).
- `gemini-3.5-flash` took 25-40 s for a two-sentence answer (it thinks by default).
- `gemini-3.8-flash` answered in about 8 s when it was available, but returned 503
  ("high demand") on several calls, and a structured-output call took 73 s once.
- The key is on the free tier: 20 requests per model per day. 3.8-flash ran out
  after a handful of investigations.
- `gemini-3.5-flash-lite` answered both demo investigations correctly in 4-5 s.

**Decision.**
- Pin `GEMINI_MODEL_ID` in config and store it, with the prompt version, on every
  investigation. Locally the pin is `gemini-3.5-flash-lite`, because the free-tier quota
  can't support a larger model for a full eval. With billing enabled, `gemini-3.8-flash`
  is the intended pin; re-record the fixtures when you change it.
- `thinking_level=low`: the model interprets numbers that code already computed.
- Each call is capped at 40 s and retried (a slow call is usually queued, and a fresh
  one often lands fast), inside a 120 s total budget. Both are settings.
- If the model fails or times out, the deterministic fallback report is used. The
  incident is never stuck waiting on the model.

**Consequences.** Recorded replays name the model they came from. Changing the pin makes
old results incomparable, which is why the eval report prints the model ID next to every
number.
