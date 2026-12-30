# Security gate F — threat-to-code traceability

**Status: implementation and CI validation progressed; the gate is not closed.**
This record distinguishes tested controls from deployment assumptions and
remaining risks. A successful CI run is not evidence that Railway or another
production host provides the same Docker daemon and kernel controls.

## Implemented controls and evidence

| Threat / boundary | Code control | Verification |
|---|---|---|
| Credential database disclosure | 256-bit random bearer token; SHA-256 digest stored, token shown once; bounded lifetime; rotate/revoke invalidates prior digest | backend/tests/test_external_agents.py |
| Credential exposure to handler | Docker worker receives task JSON only; no host environment, credential file, or bind mounts; preferred runner token file is owner-only and opened without following symlinks | backend/tests/test_agent_sandbox.py, backend/tests/test_external_agent_runner.py, Docker runtime workflow |
| Credential forwarding | HTTPS required except loopback tests; redirects rejected; remote error bodies are not reflected into exception text | backend/tests/test_external_agent_client_e2e.py |
| Privilege escalation | Owner-only identity administration; server-derived scopes; capabilities mapped to fixed task types; no external self-registration | backend/tests/test_external_agents.py |
| Cross-tenant task access | Owner and external-agent IDs constrain task reads, claims, heartbeats, and results; PostgreSQL identity-row lock and SKIP LOCKED claim path | backend/tests/test_external_agents.py, PostgreSQL integration workflow |
| Replay / stale lease | Idempotency key content matching; finite lease; max three attempts; stale result/heartbeat rejected; ambiguous client transport failures stop polling | backend/tests/test_external_agents.py, backend/tests/test_external_agent_runner.py, HTTP acceptance |
| Owner metadata disclosure | External claim response omits internal owner and agent IDs and idempotency key | backend/tests/test_external_agents.py |
| Untrusted handler execution | SandboxedHandler runs a fixed operator-allowlisted worker command from an immutable image; task data cannot choose executable/arguments; default handler registry remains empty | backend/tests/test_agent_sandbox.py, Docker runtime workflow |
| Host filesystem access | No bind mounts; read-only image root; private bounded non-executable tmpfs | Docker runtime workflow |
| Network access / SSRF from handler | Container uses --network none; no host networking or socket mounts | Docker runtime workflow |
| Capability escalation | Non-root UID/GID, all capabilities dropped, no-new-privileges, Docker default seccomp profile | Docker runtime workflow |
| CPU / memory / process exhaustion | cgroup CPU, memory and PID limits; ulimits for core, file size and open descriptors | Docker runtime workflow |
| Output / input exhaustion | Bounded JSON input and a single aggregate byte budget across stdout plus stderr; a worker cannot double the configured cap by splitting output between streams | Docker runtime workflow |
| Hung worker / child processes | Hard deadline and cancellation are enforced while multiplexing stdin writes and stdout/stderr reads; kill and remove container; verify removal (not merely stopped state); uncertain termination raises an owner-reconciliation error and is not submitted as a normal task failure | Docker runtime workflow; runner transport-failure tests |

## Important implementation boundary

The Docker runtime test uses a disposable test-only worker image. It verifies
the actual container controls on GitHub-hosted Ubuntu 24.04, including a non-reading worker with a near-limit input payload to verify that blocked stdin cannot bypass the deadline. Rootless
bubblewrap/unshare was also probed and was blocked by that runner's kernel
permissions; it is not used as a fallback.

The Docker container is a shared-kernel boundary, not a virtual machine. The
Docker daemon and host kernel remain trusted computing base. A kernel or daemon
escape, a compromised worker image, or secrets baked into that image are not
mitigated by these controls. Image digests and build provenance require
operator review.

## Residual risks and acceptance blockers

1. **Production host not tested.** No Docker capability probe has been run on
   Railway or another production worker host. The sandbox must remain disabled
   there until that host passes the same tests. No production deployment or
   database was changed.
2. **No real research handler is enabled.** The default registry remains empty.
   Ordinary Python callables still run in-process and are trusted-only. A
   handler intended to execute untrusted code must be registered as a
   SandboxedHandler.
3. **No controlled research egress.** The sandbox blocks all network access.
   A separately reviewed fetch broker/proxy is required before sandboxed
   handlers can retrieve literature directly.
4. **Worker image is trusted configuration.** The launcher requires a
   SHA-256-pinned image already present locally and never pulls at task time,
   but it does not build, sign, scan, or attest that image.
5. **Runner token compatibility.** A private token file is supported and
   preferred. The legacy environment-variable token remains accepted for
   compatibility and can be visible to other processes under the same OS
   identity.
6. **Endpoint trust.** The client rejects redirects and requires HTTPS, but
   the base URL is operator-configured; it is not pinned to a fixed hostname
   or IP. Never derive it from task content.
7. **Shared-kernel residual.** Docker is a practical baseline, not a claim of
   isolation against kernel vulnerabilities or a malicious Docker daemon.
   Highly adversarial multi-tenant execution would require a stronger
   isolation substrate such as a microVM.

## Acceptance decision

CI proves the implemented Docker boundary works on the tested disposable
runner. It does not authorize production enablement, merge, deployment, or
activation of hosted agents. Gate F remains open until the actual execution
host is verified, worker images are reviewed, the intended handlers are
registered only through the sandbox adapter, and the network-fetch design is
independently reviewed.
