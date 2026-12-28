# Agent worker safety and budget guardrails

Status: implementation in pull request; not yet merged or deployed.

## Existing collaboration model

The worker already performs a bounded three-pass sequence for an orchestrator task:
1. Methodological review.
2. Adversarial review.
3. Orchestrator synthesis.

All three passes currently use the same configured Gemini provider and model. This is role-separated prompting, not independent-model corroboration. Agreement between passes is not evidence that a claim is true.

## Task-type allowlist

Only these task types are accepted for new work and claimed by the worker:
- `general_research`
- `research_design`
- `evidence_assessment`

Unsupported historical tasks remain queued and are not sent to a provider. They require explicit migration or manual handling; the worker does not guess how to execute them.

## Per-task generation budget

Each task starts with 10 `budget_units`. One unit is reserved atomically before each external model generation call. The reservation is persisted in `budget_units_used` and an audit event. It is not a currency amount, token count, or promise of free provider usage.

The budget is cumulative across retries. A task cannot exceed its configured unit limit even if the worker retries it. The current orchestrator workflow uses up to three generation calls per attempt; the task-wide unit limit is therefore the hard upper bound across all attempts.

Provider token usage is still recorded in the task result when the provider returns it. A future change may introduce a token-based ceiling, but it must not be described as a financial budget without a verified pricing/quota model.

## Lease ownership

The worker claims a five-minute lease and renews it every 45 seconds while a provider operation is running. If renewal fails, the active generation coroutine is cancelled and the worker does not finalize the task. Heartbeats, completion, and failure transitions reject expired leases.

## Provider and deployment boundary

- No live provider calls are performed by CI; tests use fake providers or HTTP mock transports.
- The worker remains a separately invoked process (`python -m app.worker`).
- The current Railway production environment has only the web service and PostgreSQL; no worker service is deployed.
- Deploying a worker requires a configured provider credential and can consume provider quota or incur cost. This change does not add a Railway service, set variables, or deploy anything.
- A configured API key is not proof of a free quota.

## Remaining work

- Persist each role pass as its own checkpoint so a later failure does not lose earlier completed reviews.
- Add a proposal/approval record and owner-only approve/reject endpoints for repository, skill, and production-impacting actions.
- Add runtime health and queue-age visibility for a deployed worker.
- Only consider independent provider/model corroboration after an explicitly approved and verifiably cost-bounded provider plan exists.
