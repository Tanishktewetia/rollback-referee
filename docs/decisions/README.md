# Decision records

One short file per non-obvious choice, written in my own words:
`NNNN-title.md` with **Context**, **Decision**, **Alternatives rejected**, **Consequences**.

| # | Decision |
|---|---|
| [0004](0004-google-genai-instead-of-adk.md) | Call Gemini through google-genai, not Google ADK |
| [0005](0005-model-pin-and-latency-budget.md) | Model pin, thinking level and the latency budget |
| [0006](0006-azure-openai-luna-and-sol.md) | Azure OpenAI as the live model: luna by default, sol for hard cases |
| [0007](0007-postgres-is-the-queue.md) | Postgres is the job queue; Cloud Tasks only wakes a service up |
| [0008](0008-executor-never-retries-blindly.md) | The executor never retries a traffic change blindly |
| [0009](0009-recovery-needs-three-signals.md) | An incident resolves only when traffic, errors and a probe agree |
| [0010](0010-eval-runs-the-whole-system.md) | The eval runs the whole system, with the baseline behind the same model port |
| [0011](0011-prompt-v2-abstains-on-gaps.md) | Prompt v2 abstains whenever telemetry is missing |
| [0012](0012-policy-fails-closed-on-ambiguous-input.md) | The policy fails closed on ambiguous input |
| [0013](0013-interrupted-writes-become-unknown.md) | An interrupted or ambiguous traffic write becomes UNKNOWN |
