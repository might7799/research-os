"""Fail-closed Docker isolation for external-agent handler processes."""
from __future__ import annotations

import json
import os
import re
import selectors
import secrets
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from app.external_agent_client import ExternalAgentClientError


class SandboxError(RuntimeError):
    """Sanitized sandbox execution failure."""


class SandboxUnavailable(SandboxError):
    """Required container runtime is missing or unavailable."""


class SandboxTimeout(SandboxError):
    """Sandbox exceeded its wall-clock execution limit."""


class SandboxOutputLimit(SandboxError):
    """Sandbox exceeded its bounded output allowance."""


class SandboxCancelled(SandboxError):
    """Sandbox was terminated after cancellation."""


class SandboxTerminationUnconfirmed(ExternalAgentClientError):
    """The runtime could not confirm that a container stopped."""


class DockerSandbox:
    """Run a trusted, allowlisted worker command in a bounded container.

    Worker commands are operator configuration, never task-supplied.
    """

    def __init__(
        self, *, image: str, worker_commands: Mapping[str, Sequence[str]],
        docker_binary: str | None = None, memory_bytes: int = 256 * 1024 * 1024,
        cpu_limit: float = 0.5, pids_limit: int = 64, timeout_seconds: float = 60.0,
        tmpfs_bytes: int = 16 * 1024 * 1024, max_input_bytes: int = 12 * 1024,
        max_output_bytes: int = 24 * 1024,
    ) -> None:
        if not isinstance(image, str) or not (
            re.fullmatch(r"sha256:[0-9a-f]{64}", image)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:+-]*@sha256:[0-9a-f]{64}", image)
        ):
            raise ValueError("sandbox image must be pinned by immutable SHA-256 digest")
        if not isinstance(worker_commands, Mapping) or not worker_commands:
            raise ValueError("at least one trusted worker command is required")
        normalized: dict[str, tuple[str, ...]] = {}
        for worker_id, command in worker_commands.items():
            if not isinstance(worker_id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", worker_id):
                raise ValueError("invalid worker identifier")
            if not isinstance(command, Sequence) or isinstance(command, (str, bytes)) or not command:
                raise ValueError("worker command must be a non-empty argument sequence")
            args = tuple(command)
            if len(args) > 32 or any(not isinstance(arg, str) or not arg or "\x00" in arg for arg in args):
                raise ValueError("worker command contains invalid arguments")
            if not args[0].startswith("/"):
                raise ValueError("worker executable must be an absolute path inside the image")
            normalized[worker_id] = args
        if isinstance(memory_bytes, bool) or not isinstance(memory_bytes, int) or not 64 * 1024 * 1024 <= memory_bytes <= 2 * 1024 * 1024 * 1024:
            raise ValueError("memory_bytes must be between 64 MiB and 2 GiB")
        if isinstance(cpu_limit, bool) or not isinstance(cpu_limit, (int, float)) or not 0.1 <= float(cpu_limit) <= 4:
            raise ValueError("cpu_limit must be between 0.1 and 4 cores")
        if isinstance(pids_limit, bool) or not isinstance(pids_limit, int) or not 16 <= pids_limit <= 256:
            raise ValueError("pids_limit must be between 16 and 256")
        if not 1 <= float(timeout_seconds) <= 300:
            raise ValueError("timeout_seconds must be between 1 and 300")
        if not 1 * 1024 * 1024 <= tmpfs_bytes <= 64 * 1024 * 1024:
            raise ValueError("tmpfs_bytes must be between 1 MiB and 64 MiB")
        if not 1 <= max_input_bytes <= 64 * 1024 or not 1 <= max_output_bytes <= 64 * 1024:
            raise ValueError("input/output limits must be between 1 byte and 64 KiB")
        self.image = image
        self.worker_commands = normalized
        self.docker_binary = docker_binary or shutil.which("docker")
        self.memory_bytes = memory_bytes
        self.cpu_limit = float(cpu_limit)
        self.pids_limit = pids_limit
        self.timeout_seconds = float(timeout_seconds)
        self.tmpfs_bytes = tmpfs_bytes
        self.max_input_bytes = max_input_bytes
        self.max_output_bytes = max_output_bytes

    def _docker(self, *args: str, timeout: float = 5.0) -> subprocess.CompletedProcess[str]:
        if not self.docker_binary:
            raise SandboxUnavailable("Docker CLI is unavailable; refusing in-process fallback")
        try:
            return subprocess.run(
                [self.docker_binary, *args], text=True, capture_output=True,
                timeout=timeout, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise SandboxUnavailable("Docker engine could not be reached") from None

    def _stop_container(self, name: str, process: subprocess.Popen[bytes] | None) -> bool:
        if self.docker_binary:
            for action in (("kill", name), ("rm", "-f", name)):
                try:
                    self._docker(*action, timeout=4)
                except SandboxUnavailable:
                    pass
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        if not self.docker_binary:
            return False
        try:
            inspect = self._docker("inspect", name, "--format", "{{.State.Running}}", timeout=4)
            if inspect.returncode == 0 and inspect.stdout.strip() != "false":
                return False
            remaining = self._docker("ps", "-a", "--filter", f"name={name}", "--format", "{{.Names}}", timeout=4)
            return remaining.returncode == 0 and not remaining.stdout.strip()
        except SandboxUnavailable:
            return False

    def _terminate_or_raise(self, name: str, process: subprocess.Popen[bytes] | None) -> None:
        if not self._stop_container(name, process):
            raise SandboxTerminationUnconfirmed(
                "Container termination could not be confirmed; task state requires owner reconciliation"
            )

    def run(
        self, worker_id: str, payload: dict[str, Any], *,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        command = self.worker_commands.get(worker_id)
        if command is None:
            raise SandboxError("No sandbox worker is registered for this task type")
        if not isinstance(payload, dict):
            raise SandboxError("Sandbox input must be a JSON object")
        try:
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError):
            raise SandboxError("Sandbox input is not JSON serializable") from None
        if len(encoded) > self.max_input_bytes:
            raise SandboxError("Sandbox input exceeded its size limit")
        if cancelled is not None and cancelled():
            raise SandboxCancelled("Sandbox task was cancelled before launch")
        if not self.docker_binary:
            raise SandboxUnavailable("Docker CLI is unavailable; refusing in-process fallback")
        engine = self._docker("version", "--format", "{{.Server.Version}}", timeout=5)
        if engine.returncode != 0 or not engine.stdout.strip():
            raise SandboxUnavailable("Docker engine is unavailable; refusing in-process fallback")
        image = self._docker("image", "inspect", self.image, "--format", "{{.Id}}", timeout=5)
        if image.returncode != 0 or (self.image.startswith("sha256:") and image.stdout.strip() != self.image):
            raise SandboxUnavailable("Pinned sandbox image is not present locally; network pulls are disabled")

        name = f"research-os-agent-{secrets.token_hex(12)}"
        args = [
            self.docker_binary, "run", "--rm", "--name", name, "--interactive", "--init",
            "--pull=never", "--network", "none", "--read-only",
            "--tmpfs", f"/tmp:rw,noexec,nosuid,nodev,size={self.tmpfs_bytes}",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--pids-limit", str(self.pids_limit), "--memory", str(self.memory_bytes),
            "--memory-swap", str(self.memory_bytes), "--cpus", str(self.cpu_limit),
            "--ulimit", "core=0:0", "--ulimit", "nofile=64:64",
            "--ulimit", "fsize=1048576:1048576", "--user", "65534:65534",
            "--workdir", "/tmp", "--entrypoint", command[0], self.image, *command[1:],
        ]
        process: subprocess.Popen[bytes] | None = None
        selector = selectors.DefaultSelector()
        stdout, stderr = bytearray(), bytearray()
        deadline = time.monotonic() + self.timeout_seconds
        try:
            process = subprocess.Popen(
                args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                bufsize=0, start_new_session=True,
            )
            assert process.stdin is not None and process.stdout is not None and process.stderr is not None
            # Supervise stdin writes in the same deadline/cancellation loop as
            # output reads. A worker that never consumes a large input must not
            # block the runner before its wall-clock deadline is enforced.
            for stream in (process.stdin, process.stdout, process.stderr):
                os.set_blocking(stream.fileno(), False)
            pending_input = memoryview(encoded)
            selector.register(process.stdin, selectors.EVENT_WRITE, "stdin")
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            while selector.get_map():
                if cancelled is not None and cancelled():
                    self._terminate_or_raise(name, process)
                    raise SandboxCancelled("Sandbox task was cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._terminate_or_raise(name, process)
                    raise SandboxTimeout("Sandbox worker exceeded its execution deadline")
                for key, _ in selector.select(timeout=min(0.1, remaining)):
                    if key.data == "stdin":
                        try:
                            written = os.write(key.fileobj.fileno(), pending_input[:8192])
                        except (BrokenPipeError, OSError):
                            written = 0
                            pending_input = memoryview(b"")
                        else:
                            pending_input = pending_input[written:]
                        if not pending_input:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                        continue
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                        continue
                    target = stdout if key.data == "stdout" else stderr
                    target.extend(chunk)
                    # The limit applies to the combined streams. Checking each
                    # independently would permit up to twice the configured cap.
                    if len(stdout) + len(stderr) > self.max_output_bytes:
                        self._terminate_or_raise(name, process)
                        raise SandboxOutputLimit("Sandbox worker exceeded its combined output limit")
            return_code = process.wait(timeout=2)
            self._terminate_or_raise(name, process)
        except (SandboxCancelled, SandboxTimeout, SandboxOutputLimit):
            raise
        except (OSError, subprocess.SubprocessError, AssertionError):
            if process is not None:
                self._terminate_or_raise(name, process)
            raise SandboxUnavailable("Sandbox process could not be started or supervised") from None
        finally:
            selector.close()
            if process is not None:
                for stream in (process.stdin, process.stdout, process.stderr):
                    if stream is not None and not stream.closed:
                        try:
                            stream.close()
                        except OSError:
                            pass
                if process.poll() is None:
                    self._terminate_or_raise(name, process)
        if return_code != 0:
            raise SandboxError("Sandbox worker exited unsuccessfully")
        try:
            result = json.loads(stdout.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise SandboxError("Sandbox worker returned invalid JSON") from None
        if not isinstance(result, dict):
            raise SandboxError("Sandbox worker returned an unexpected result shape")
        return result


class SandboxedHandler:
    """Adapt a DockerSandbox worker to the external-agent runner handler API."""

    def __init__(self, sandbox: DockerSandbox, worker_id: str):
        if worker_id not in sandbox.worker_commands:
            raise ValueError("worker_id is not registered in the sandbox")
        self.sandbox = sandbox
        self.worker_id = worker_id

    def __call__(self, task: dict[str, Any]) -> dict[str, Any]:
        has_cancellation = getattr(task, "cancellation_requested", None) is not None
        return self.sandbox.run(
            self.worker_id, dict(task),
            cancelled=(lambda: bool(task.cancellation_requested)) if has_cancellation else None,
        )
