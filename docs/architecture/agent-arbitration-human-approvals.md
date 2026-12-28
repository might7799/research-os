# Agent Arbitration and Human Decision Protocol

## Scope

This increment adds a deterministic arbitration packet and an append-only human decision journal on top of durable reviewer checkpoints. It does not claim semantic consensus detection, scientific adjudication, or autonomous approval.

## Structural arbitration packet

For each review run, the API derives a packet from persisted checkpoints:

- whether the methodological and adversarial reviewer roles are both present;
- whether provider/model provenance is available;
- whether the two roles used the same recorded provider and model;
- the explicit state that semantic agreement is not assessed and conflicts remain unresolved.

The packet is deliberately conservative. It does not compare prose and infer agreement, count votes, rank agents, or declare a claim true. A model/provider difference is provenance metadata, not proof of epistemic independence. Missing provider/model metadata is reported as incomplete, not treated as equality.

## Human decision journal

The task owner may append one of three decisions to a completed review run:

- `approve`: accept this review package for the owner's next research workflow step;
- `reject`: reject this review package;
- `request_revision`: request a further revision.

A rationale of 20–4000 characters is mandatory. Decisions are append-only and ordered; a later decision does not erase the earlier record. The API exposes the full history and the latest decision.

The decision applies only to the review workflow package. It does not:
- approve the scientific truth of a claim;
- authenticate a source or quotation;
- change claim status, evidence relation, evidence quality, or task result;
- trigger a new model call, task retry, code change, merge, or deployment.

Only the authenticated owner of the task can submit or read its decisions. Unknown and foreign-owned task/run identifiers return not-found responses. Only completed review runs containing both reviewer roles are eligible for a decision.

## API

- `GET /api/agent-tasks/{task_id}/reviews`: returns checkpoints, structural arbitration packet, decision history, and current decision.
- `POST /api/agent-tasks/{task_id}/reviews/{review_run_id}/decision`: appends an owner decision.

Example request:

```json
{
  "decision": "request_revision",
  "rationale": "The allocation unit and analysis plan need to be specified before relying on this review package."
}
```

## Persistence and migration

SQLite and PostgreSQL use an additive `agent_review_decisions` table with foreign keys, a constrained decision vocabulary, a bounded rationale, and an index for run history. No existing decision data is rewritten. The PostgreSQL bootstrap creates the table when absent.

## Verification gates

- Structural packet marks missing reviewer roles as incomplete.
- Same-provider/model runs are explicitly labelled role-separated, not independent.
- Incomplete/failed review runs cannot receive a human decision.
- Decision history is append-only and tenant-scoped.
- A human decision leaves the underlying task status and scientific records unchanged.
- SQLite and PostgreSQL integration, backend, frontend, and production Docker checks must pass before merge.

## Non-goals

No LLM-based semantic arbitration, voting, automated claim grading, independent-model corroboration claim, user-role hierarchy, worker service deployment, live provider invocation in CI, or production mutation is introduced by this increment.
