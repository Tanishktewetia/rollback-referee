# 0004: Call Gemini through google-genai, not Google ADK

**Context.** The build plan picked Google ADK with one `LlmAgent` and five tools. The
investigation needs three things from the agent layer: tools for extra reads, an output
that must match the `InvestigationReport` schema, and a hard budget (8 tool calls, 2
tool turns, a total time limit) that the worker enforces.

**Decision.** Use the google-genai SDK directly and run the tool loop in our own code
(`apps/worker/src/rr_worker/agent/adapters.py`). Tool turns send function declarations;
the final turn sends `response_json_schema`. If the model already answered in JSON
without tools, that answer is validated and used.

**Alternatives rejected.**
- ADK `LlmAgent` with `output_schema`: an agent with an output schema can't also use
  tools, so it would need two agents or a tool-free run.
- ADK's runner and session service: state, retries and history already live in
  Postgres (jobs, investigations, evidence). A second state store would duplicate them.

**Consequences.** About 150 lines of our own loop instead of a framework. The budget is
explicit and tested. Switching between Vertex AI (production, service account auth) and
the Developer API (local, API key) is one setting. We lose ADK's built-in tracing UI;
tool calls, tokens and cost are stored on every investigation row instead.
