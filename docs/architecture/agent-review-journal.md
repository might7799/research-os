# Agent Review Journal and Collaboration Engine

## Status

Architecture decision record and implementation contract. This document does not claim that durable review checkpoints, independent model execution, arbitration, or human approvals are implemented.

## Decision

Persist each role's completed review output as an append-only checkpoint attached to a task attempt. A retry creates a new review run; it must not overwrite checkpoints from an earlier attempt. The orchestrator may synthesize only after the configured reviewer checkpoints have completed.

## Review run identity and provenance

Each review run records:

- stable run ID, parent task ID, tenant/user ID, and worker identity;
- task attempt number and workflow version;
- lifecycle status (running, completed, failed, interrupted);
- provider and model identifiers for each checkpoint;
- timestamps and bounded error code;
- ordered checkpoints, each with role/agent ID, sequence, status, input SHA-256 digest, output, and non-sensitive usage metadata.

Raw prompts and private source documents are not duplicated into the journal. The digest makes the exact prompt configuration auditable only when the corresponding prompt is available elsewhere; it is not a substitute for preserving versioned prompt templates.

## Isolation and lease safety

- Every read is scoped by both task ID and authenticated user ID.
- A checkpoint write is accepted only while the worker still owns a non-expired task lease.
- The worker may not append a checkpoint after losing its lease.
- Checkpoint sequence numbers are unique within a run; retries use a new attempt/run.
- Outputs are size-bounded. Provider calls remain subject to the existing task generation budget.
- A later stage failure must not delete earlier completed checkpoints.

## Review ordering and scientific limits

- Methodological and adversarial reviews must receive the original task context, not each other's output.
- The orchestrator receives both completed reports only after both exist.
- Existing provider/model identity must be displayed. Role-separated prompting with one model is not independent-model corroboration.
- Agreement is not evidence. Disagreement remains visible until supported by traceable evidence or human adjudication.
- Review outputs do not automatically change claim status, evidence relation, source authenticity, or scientific truth.

## API contract

Authenticated task owners may retrieve review runs and ordered checkpoints for their own task. A task belonging to another user returns the same not-found response as a nonexistent task. Worker identities, lease tokens, raw prompts, and secrets are never returned.

## Failure and retry semantics

- A run is created for each claimed task attempt.
- Each successful role response is persisted immediately.
- A provider failure marks the current run failed while preserving earlier checkpoints.
- Worker cancellation marks the run interrupted where possible; lease expiry remains the recovery mechanism.
- Retrying a task creates a new run rather than mutating the prior run.
- Duplicate checkpoint sequence writes are idempotent and do not replace the first stored output.

## Verification required before merge

1. SQLite and PostgreSQL 18 schema/migration tests.
2. End-to-end worker tests with fake providers; no live Gemini calls in CI.
3. Persistence after first reviewer succeeds and second reviewer fails.
4. Retry creates a new run and preserves prior checkpoints.
5. Lease expiry prevents late checkpoint writes.
6. Tenant isolation for list and detail endpoints.
7. Duplicate checkpoint sequence cannot overwrite existing content.
8. Budget exhaustion stops further generation without losing earlier checkpoints.
9. API response does not expose worker IDs, prompt text, secrets, or internal lease data.
10. Existing attachment, agent queue, backend, frontend, and Docker checks remain green.

## Explicit non-goals for this increment

- No new Railway worker service or production resource.
- No production database mutation until a reviewed migration is approved for deployment.
- No automatic evidence grading or claim-status promotion.
- No independent-model claim unless distinct providers/models are actually configured and tested.
- No self-modifying code, skills, deployment, or automatic merge.
- Human approval and arbitration workflows are subsequent increments, not implied by this journal.
