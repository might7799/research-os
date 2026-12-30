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

The default handler registry is empty: a research task without an
explicitly registered implementation is failed with a fixed
`unsupported_local_handler` code. This prevents a placeholder from being
reported as completed research.

A deterministic intake receipt is retained only as an opt-in protocol-test
fixture. It hashes the task input and reports
`scientific_assessment=not_performed`; it does not answer the research
objective. Enable it only in disposable tests with
`RESEARCH_OS_ENABLE_RECEIPT_HANDLER=1`. Never use this fixture as a research
agent or as evidence that a research task was completed.

Transport/authentication errors are not blindly converted into task failures.
Because a claim, heartbeat, or result request may have reached the server even
when its response was lost, the runner stops on an ambiguous API failure
instead of claiming more work. Operators should reconcile task state through
the owner API before manually replaying work.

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

The token is read from the environment and is never printed by the runner. The receipt-only fixture is disabled unless explicitly enabled as described above.
The process does not create identities, assign tasks, or modify server
configuration. Run one process per external identity.

The HTTP acceptance suite also exercises crash recovery: a disposable runner
process claims a task and exits abruptly before heartbeat/result submission; the
test expires that lease in its disposable database, starts a fresh runner for
the same identity, and verifies bounded reclaim and the final audit sequence.

## Scope and limitations

- This is a reference runner, not a hardened multi-tenant execution sandbox.
  The CI capability probe in
  `.github/workflows/agent-sandbox-probe.yml` tests whether a disposable
  Ubuntu runner can create user, mount, PID, network, IPC, and UTS namespaces;
  hide host temporary files; keep the root mount read-only; block loopback
  access to a host listener; enforce CPU/address-space rlimits; and kill a
  process group. Passing that probe establishes only that those primitives
  work in that CI job. It does not prove a production sandbox, cgroup
  enforcement, a minimal filesystem allowlist, or safe handler integration.
- The task-count limit is preserved across transport failures: the runner stops instead of retrying after a claim, heartbeat, or result request fails ambiguously. The wall-clock limit is checked between polling iterations; it does not forcibly interrupt an in-flight HTTP request or an individual handler. HTTP requests have a client timeout, but handlers execute in the runner process and must be trusted local code; an uncooperative handler can still run beyond the polling deadline.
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


## Docker-isolated handlers

DockerSandbox provides an opt-in process boundary for handlers packaged in a
prebuilt worker image. The image reference must be pinned by SHA-256 digest (or
an immutable local image ID). Worker executable/arguments are an operator-owned
allowlist; task payloads cannot choose a command. The image must already exist
locally: the runner uses --pull=never.

Each invocation uses a fresh container with:
- no network (--network none);
- read-only image root and a private, bounded, non-executable /tmp tmpfs;
- non-root UID/GID 65534, all Linux capabilities dropped, and no-new-privileges;
- cgroup memory, CPU, and PID limits;
- core dump, file-size, and file-descriptor limits;
- bounded JSON input/output and a hard wall-clock deadline;
- container kill/removal on timeout, output overflow, or lease cancellation.
  If the Docker daemon cannot confirm termination, the runner raises an
  owner-reconciliation error and does not submit a task-failed result.

No host directories, host environment variables, provider credentials, or
Docker socket are mounted or passed to the worker. The worker image itself is
part of the trust boundary: it must not contain secrets, and its digest and
build provenance must be reviewed. Networkless execution means research
handlers cannot directly browse the web; controlled egress through a separate
broker/proxy is not implemented.

The CLI can construct the adapter registry from explicit operator-owned
environment configuration. It remains disabled by default. To opt in on a
disposable, verified worker host, set `RESEARCH_OS_ENABLE_DOCKER_SANDBOX=1`,
`RESEARCH_OS_SANDBOX_IMAGE` to a locally available immutable SHA-256 image
reference, and `RESEARCH_OS_SANDBOX_WORKER_COMMANDS` to a JSON object mapping
only approved task types (`general_research`, `research_design`,
`evidence_assessment`) to fixed argument arrays, for example:

```bash
RESEARCH_OS_ENABLE_DOCKER_SANDBOX=1
RESEARCH_OS_SANDBOX_IMAGE=sha256:<64-hex-digest>
RESEARCH_OS_SANDBOX_WORKER_COMMANDS='{"general_research":["/opt/research-os/worker"]}'
```

These values are operator configuration, never task fields. The CLI rejects
unknown task types, malformed command maps, missing image/command values, and
attempts to combine the sandbox with the receipt-only test handler. The
default registry remains empty; no real research handler is enabled by this
change. Ordinary Python callables still execute inside the runner process and
are suitable only for trusted local code. If Docker is unavailable, the pinned image is absent, or the runtime
cannot enforce its container settings, the sandbox raises an error and does
not fall back to in-process execution.

The CI runtime test builds a disposable test-only image and checks namespace,
filesystem, network, capability, cgroup, timeout, output, and cancellation
boundaries. It does not certify Railway or another production host. The
production host must independently pass the same capability and acceptance
checks before any untrusted handler is enabled.


## Runner credential storage

Prefer RESEARCH_OS_AGENT_TOKEN_FILE pointing to an absolute regular file owned by
the runner user with permissions 0600 or stricter. The runner opens it without
following symlinks and reads at most 256 bytes. Do not set the token-file and
token environment variables together. RESEARCH_OS_AGENT_TOKEN remains a legacy
fallback for compatibility, but environment values may be visible to other
processes running under the same OS identity; avoid it on shared hosts.
