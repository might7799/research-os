# Standalone external-agent reference runner

## Implemented

`backend/app/external_agent_runner.py` is a separate-process runner that uses
`ExternalAgentClient` to claim at most one task per polling iteration, renew
its lease immediately before local handling and periodically while a handler
runs, submit a terminal result, and poll with a bounded interval. Continuous
polling is bounded by both a mandatory task-count limit (default 1, maximum
10,000) and a mandatory wall-clock limit (default 3,600 seconds, maximum
86,400 seconds). A zero/unlimited task count is rejected. The default lease is
120 seconds and the runner renews it every 30 seconds. SIGINT/SIGTERM request a graceful stop; the
runner stops claiming new tasks.

The built-in handler is deliberately a deterministic intake receipt. It
hashes the task input and reports `scientific_assessment=not_performed`.
It does not answer the research objective, execute task-supplied code, access
the filesystem/network on behalf of a task, or call an AI provider. Unknown
task types without a registered handler are failed with a fixed error code.

Transport/authentication errors are not blindly converted into task failures:
the server may have accepted a preceding request, so the runner logs a
sanitized error and retries polling after bounded backoff. Operators should
reconcile task state through the owner API before manually replaying work.

## Run locally

Use a disposable Research OS environment with the external-agent schema enabled
and an owner-created active agent credential. Do not use production credentials
or a production database.

Set:

- `RESEARCH_OS_AGENT_BASE_URL`: HTTPS API origin (HTTP is accepted only for loopback).
- `RESEARCH_OS_AGENT_TOKEN`: owner-issued external-agent bearer token.

Examples:

```bash
PYTHONPATH=backend python -m app.external_agent_runner --once
PYTHONPATH=backend python -m app.external_agent_runner --max-tasks 5 --max-runtime-seconds 900 --poll-seconds 1
```

The token is read from the environment and is never printed by the runner.
The process does not create identities, assign tasks, or modify server
configuration. Run one process per external identity.

The HTTP acceptance suite also exercises crash recovery: a disposable runner
process claims a task and exits abruptly before heartbeat/result submission; the
test expires that lease in its disposable database, starts a fresh runner for
the same identity, and verifies bounded reclaim and the final audit sequence.

## Scope and limitations

- This is a reference runner, not a hardened multi-tenant execution sandbox.
- The task-count and wall-clock limits bound polling, not the execution time of an individual handler. Handlers execute in the runner process and must be trusted local code; an uncooperative handler can still run beyond the polling deadline.
- The included handler is a receipt-only fixture, not a research agent.
- The runner heartbeats immediately before handler execution and renews the
  lease on a background thread while a handler runs. Handlers receive an
  `AgentTaskContext`, a dictionary-compatible task payload exposing
  `cancellation_requested`, `wait_for_cancellation(timeout)`, and
  `raise_if_cancelled()`. Cooperative handlers should check this signal in
  bounded loops and stop promptly when lease renewal fails. The runner refuses
  to submit a success result after renewal failure and leaves task-state
  reconciliation to the owner. Arbitrary synchronous handlers that ignore the
  signal still cannot be forcibly interrupted; handlers must remain trusted.
- No production worker, Railway service, provider key, AI call, webhook,
  repository write, or automatic approval/deployment is involved.
