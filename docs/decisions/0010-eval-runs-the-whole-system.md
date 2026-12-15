# 0010: The eval runs the whole system, with the baseline behind the same model port

**Context.** Scoring the model's JSON in isolation says nothing about what happens next:
whether a correct diagnosis survives the policy, whether a deploy during review is
caught, whether recovery is proven. And a baseline scored on a different path can't be
compared fairly.

**Decision.**
- `make eval` runs every fixture through intake, worker, policy, executor (fake Run
  Admin), verifier and sweep in one process on a fake clock, against Postgres.
- Each fixture runs twice: once with the agent, once with the 5x-within-15-minutes rule
  behind the same `InvestigatorModel` port. The rule's verdict is also scored raw, with
  no policy and no state machine.
- `MODEL=replay` returns outputs recorded from a live run at the same simulated minute.
  If a replayed report no longer validates, the harness has drifted from the recording,
  and the run fails instead of quietly scoring the fallback.
- Live runs (`--model azure_openai --runs 3`) report mean and range; replay is N=1 and
  says so.

**Consequences.** The first full run found a real bug the unit tests missed (the
intake upsert broke after Postgres switched to a generic plan). The comparison also
shows honestly where the model adds nothing: on outcome, the policy gates already
decide most families, and the model's value is diagnosis and abstention.
