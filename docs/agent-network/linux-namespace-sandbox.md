# Docker sandbox v1

## Implemented boundary

`backend/app/external_agent_sandbox.py` runs commands in a disposable Docker
container using a preloaded, owner-controlled image. It resolves the configured
image to an immutable local image ID and never pulls images at runtime.

Each container has:
- `--network none`; no external network access.
- A read-only root filesystem and a read-only `/input` bind mount.
- Only bounded tmpfs write locations at `/work` and `/tmp`.
- A non-root UID (65534), all Linux capabilities dropped, and
  `no-new-privileges`.
- Docker's default seccomp profile.
- Cgroup-enforced aggregate memory, CPU quota, and PID limits.
- Per-process CPU, file-size, and open-file limits.
- A wall-clock timeout enforced both by the host client and an in-container
  supervisor; the container is auto-removed on exit. Exit code 124 is reserved
  for supervisor timeout (a command's own exit code 124 is remapped to 125).
- A sanitized environment, bounded input files, bounded stdout/stderr, and
  direct argv execution (no implicit shell).

The host runner does not mount its Docker socket, home directory, application
source, secrets, or database into the sandbox. The only host path mounted into
the container is the per-task input directory, read-only. An in-container
supervisor independently enforces the wall-clock deadline; Docker auto-removes
the container after exit, so a crashed host client does not leave a running task
behind.

## Requirements and fail-closed behavior

- Linux host with a working Docker CLI and daemon.
- A trusted sandbox image already loaded locally and selected through
  `RESEARCH_OS_SANDBOX_IMAGE`.
- No image pull or automatic image build occurs during task execution.
- Missing Docker, daemon access, image, or required resource controls causes
  execution to be refused. There is no host-process fallback.

The CI test fixture builds `backend/sandbox/Dockerfile` locally and exercises
the real Docker isolation path. This proves the GitHub Actions runner supports
the tested configuration; it does not prove Railway has a Docker daemon or
that production can use this sandbox.

## Explicit limits and non-claims

- The sandbox is an execution primitive only and is not yet wired to external
  agent task dispatch. Existing handlers remain trusted local code.
- It is not a guarantee against Docker daemon vulnerabilities, container
  runtime escapes, or kernel vulnerabilities. The host and Docker daemon
  remain trusted.
- No custom seccomp profile is supplied; Docker's default profile is used.
- Resource settings are bounded by the host's Docker/cgroup implementation;
  if the daemon rejects required limits, container creation fails closed.
- Task-supplied code is not currently executed by the reference runner.

## Acceptance coverage

Tests verify Docker capability, no network, host-path invisibility, read-only
root and input mounts, bounded work/tmp storage, aggregate memory and PID
limits, wall-clock termination after host-client death, stale temporary-directory
cleanup, traversal rejection, and fail-closed behavior
when Docker is unavailable.
