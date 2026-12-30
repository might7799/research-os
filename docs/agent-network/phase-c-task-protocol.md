# Phase C — external agent task protocol

**Status:** Implemented in code on the Phase B/C branch; CI verification is tracked by PR #92. Not deployed or enabled in production.

## Complete request lifecycle

1. The project owner creates a task assigned to one existing external identity:
   `POST /api/agent-network/v1/agents/{agent_id}/tasks`
2. The external agent authenticates with its opaque bearer token and pulls only its own eligible task:
   `POST /api/agent-network/v1/tasks/claim`
3. While working, it renews the lease:
   `POST /api/agent-network/v1/tasks/{task_id}/heartbeat`
4. It submits a terminal success or failure:
   `POST /api/agent-network/v1/tasks/{task_id}/result`
5. The owner can cancel a queued or running task; cancellation invalidates its lease:\n   `POST /api/agent-network/v1/tasks/{task_id}/cancel`\n6. The owner reads the final task and its audit history:
   `GET /api/agent-network/v1/tasks/{task_id}`
   `GET /api/agent-network/v1/tasks/{task_id}/events`

## Supported task types and capabilities

| Capability | Permitted task type |
|---|---|
| research.literature_review | general_research |
| research.methodology_review | research_design |
| research.evidence_audit | evidence_assessment |

The server grants task scopes only when at least one supported research capability is declared. Task claiming also filters by the capability-to-task mapping. Engineering and security capabilities do not implicitly grant research task access.

## Protocol limits

- Objective: 1–4,000 characters.
- Context: JSON object up to 12 KB.
- Result: JSON object up to 24 KB.
- Active queued/running tasks: at most 20 per external identity.
- Lease: 15–300 seconds; default 120 seconds.
- Attempts: at most 3. An expired lease may be reclaimed; after the final exhausted lease, the task becomes failed.
- Idempotency key: up to 128 characters, scoped to owner and external identity. Reusing a key with different content returns conflict.

## Isolation and state rules

- Tasks are stored in separate external task tables, not the internal worker queue.
- Each task is assigned to exactly one external identity and owner.
- PostgreSQL claims use row locking with SKIP LOCKED; SQLite uses a single conditional UPDATE.
- Heartbeat and result submission require the same authenticated identity and a non-expired running lease.
- Suspended, revoked, or expired credentials cannot call task endpoints.
- The owner can read only tasks under the configured owner identity.
- Task events record creation, claim, heartbeat, cancellation, success, and failure. Result bodies are not copied into event metadata.

## What Phase C does not do

No model/provider calls, autonomous agent execution, callbacks, webhooks, source retrieval, code execution, sandbox, GitHub operations, merge, or deployment are part of this protocol. An external agent is an authenticated client that must poll and execute work in its own environment. Resource/cost metering remains a separate control requirement before enabling hosted agents.
