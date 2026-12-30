# External agent reference client and live HTTP acceptance test

## Implemented

- `backend/app/external_agent_client.py` is a synchronous, dependency-free Python client for the v1 external-agent API.
- Supports identity discovery, task claim, lease heartbeat, and terminal result submission.
- Requires HTTPS outside loopback; HTTP is accepted only for local tests.
- Rejects URL credentials/query/fragment, bounds timeout, redacts the bearer token from repr, and refuses redirects to prevent forwarding credentials to another origin.
- Uses only Python's standard library; no model SDK or provider dependency.

## Real HTTP acceptance test

`backend/tests/test_external_agent_client_e2e.py` starts the actual FastAPI app with Uvicorn on an ephemeral loopback TCP port. The owner registers and creates an external identity/task over HTTP. The reference client then performs identity discovery, claim, heartbeat, and result submission over a separate HTTP client connection. The owner verifies the terminal task and ordered audit events over HTTP.

The expected event sequence is `created → claimed → heartbeat → succeeded`. The test also confirms that invalid credentials receive HTTP 401 and that the deterministic result records zero provider calls.

This is a local process/network integration test against the repository application and SQLite test database. It is not a deployed-production test, a PostgreSQL network test, an independent AI agent, or evidence of scientific correctness. It makes no external network calls and invokes no model/provider.

## Run

From the repository root, with the backend dependencies installed:

```bash
PYTHONPATH=backend AGENT_NETWORK_SCHEMA_ENABLED=1 pytest backend/tests/test_external_agent_client_e2e.py -q
```

The test creates a temporary test account and task in the configured test database. Use a disposable local/CI database, never a production database.

## Merge-chain update — 2026-12-30

The parent external identity/task protocol (PR #92) was merged to `main` after additional regression coverage for credential-expiry rechecks, accurate granted-scope audit metadata, and compare-and-swap token rotation. The reference client remains a separate HTTP-only client: it performs no model inference and requires an independently operated agent process.
