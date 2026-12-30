# Standalone external-agent reference runner

## Implemented

`backend/app/external_agent_runner.py` is a separate-process runner that uses
`ExternalAgentClient` to claim at most one task per polling iteration, renew
its lease immediately before local handling, submit a terminal result, and
poll with a bounded interval. SIGINT/SIGTERM request a graceful stop; the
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
PYTHONPATH=backend python -m app.external_agent_runner --max-tasks 5 --poll-seconds 1
```

The token is read from the environment and is never printed by the runner.
The process does not create identities, assign tasks, or modify server
configuration. Run one process per external identity.

## Scope and limitations

- This is a reference runner, not a hardened multi-tenant execution sandbox.
- Handlers execute in the runner process and must be trusted local code.
- The included handler is a receipt-only fixture, not a research agent.
- The runner heartbeats immediately before handler execution; it does not
  provide background lease renewal during long-running handlers. Handlers
  must remain shorter than the lease or implement a future cancellable
  heartbeat-aware execution contract.
- No production worker, Railway service, provider key, AI call, webhook,
  repository write, or automatic approval/deployment is involved.
