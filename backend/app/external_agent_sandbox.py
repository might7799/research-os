"""Fail-closed Docker sandbox for bounded, untrusted commands.

This module is an execution primitive only. The external-agent reference runner
does not automatically dispatch task payloads to it.
"""
from __future__ import annotations

import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Mapping, Sequence


class SandboxUnavailableError(RuntimeError):
    """Raised when Docker, its daemon, or the configured image is unavailable."""


class SandboxInputError(ValueError):
    """Raised when command, environment, or input files violate sandbox limits."""


@dataclass(frozen=True)
class SandboxLimits:
    wall_seconds: float = 10.0
    cpu_seconds: int = 5
    cpus: float = 1.0
    memory_bytes: int = 256 * 1024 * 1024
    file_bytes: int = 1024 * 1024
    max_processes: int = 32
    max_open_files: int = 64
    work_bytes: int = 32 * 1024 * 1024
    tmp_bytes: int = 16 * 1024 * 1024
    input_bytes: int = 10 * 1024 * 1024
    output_bytes: int = 64 * 1024


@dataclass(frozen=True)
class SandboxResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    output_truncated: bool
    duration_seconds: float



def _cleanup_stale_sandbox_tempdirs(
    root: Path | None = None, *, max_age_seconds: float = 3600.0
) -> None:
    """Remove abandoned host input directories left by a crashed client."""
    temp_root = root or Path(tempfile.gettempdir())
    now = time.time()
    try:
        candidates = list(temp_root.glob("research-os-sandbox-*"))
    except OSError:
        return
    for candidate in candidates:
        try:
            info = candidate.lstat()
            if (
                not candidate.is_dir()
                or candidate.is_symlink()
                or info.st_uid != os.getuid()
                or now - info.st_mtime < max_age_seconds
            ):
                continue
            for child in candidate.rglob("*"):
                try:
                    child.chmod(0o700 if child.is_dir() else 0o600)
                except OSError:
                    pass
            candidate.chmod(0o700)
            shutil.rmtree(candidate, ignore_errors=True)
        except OSError:
            continue


def _docker_path() -> str:
    docker = shutil.which("docker")
    if not docker:
        raise SandboxUnavailableError("Docker CLI is unavailable; command execution was refused")
    return docker


def _image_id(docker: str, image: str | None) -> str:
    selected = (image or os.getenv("RESEARCH_OS_SANDBOX_IMAGE", "")).strip()
    if not selected or len(selected) > 255 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*", selected):
        raise SandboxUnavailableError("A valid, preloaded sandbox image must be configured")
    inspected = subprocess.run(
        [docker, "image", "inspect", "--format", "{{.Id}}", selected],
        capture_output=True, text=True, timeout=10, check=False,
    )
    resolved = inspected.stdout.strip()
    if inspected.returncode != 0 or not re.fullmatch(r"sha256:[0-9a-f]{64}", resolved):
        raise SandboxUnavailableError("Configured sandbox image is not available locally; pulling is disabled")
    return resolved


def _validate_limits(limits: SandboxLimits) -> None:
    try:
        wall = float(limits.wall_seconds)
        cpus = float(limits.cpus)
    except (TypeError, ValueError):
        raise SandboxInputError("Wall-clock and CPU limits must be numeric") from None
    if not 0.1 <= wall <= 300:
        raise SandboxInputError("wall_seconds must be between 0.1 and 300")
    if not 0.1 <= cpus <= 4:
        raise SandboxInputError("cpus must be between 0.1 and 4")
    bounds = {
        "cpu_seconds": (1, 300),
        "memory_bytes": (64 * 1024 * 1024, 4 * 1024 * 1024 * 1024),
        "file_bytes": (1024, 64 * 1024 * 1024),
        "max_processes": (1, 256),
        "max_open_files": (8, 1024),
        "work_bytes": (1024 * 1024, 256 * 1024 * 1024),
        "tmp_bytes": (1024 * 1024, 128 * 1024 * 1024),
        "input_bytes": (0, 64 * 1024 * 1024),
        "output_bytes": (1024, 1024 * 1024),
    }
    for name, (minimum, maximum) in bounds.items():
        value = getattr(limits, name)
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
            raise SandboxInputError(f"{name} is outside the allowed range")


def _prepare_inputs(directory: Path, files: Mapping[str, str | bytes], limit: int) -> None:
    total = 0
    if len(files) > 256:
        raise SandboxInputError("Too many input files")
    for raw_name, content in files.items():
        if not isinstance(raw_name, str) or not raw_name or "\x00" in raw_name:
            raise SandboxInputError("Invalid input file path")
        relative = PurePosixPath(raw_name)
        if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
            raise SandboxInputError("Input file paths must be relative and traversal-free")
        if not isinstance(content, (str, bytes)):
            raise SandboxInputError("Input file content must be text or bytes")
        data = content.encode("utf-8") if isinstance(content, str) else content
        total += len(data)
        if total > limit:
            raise SandboxInputError("Total input files exceed the configured limit")
        target = directory.joinpath(*relative.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o444)
    for path in sorted(directory.rglob("*"), reverse=True):
        if path.is_dir():
            path.chmod(0o555)
    directory.chmod(0o555)


def _read_text(buffer: bytearray) -> str:
    return bytes(buffer).decode("utf-8", errors="replace")


def _docker_kill(docker: str, container_id: str) -> None:
    subprocess.run(
        [docker, "kill", container_id],
        capture_output=True, text=True, timeout=5, check=False,
    )


def run_sandboxed(
    argv: Sequence[str],
    *,
    input_files: Mapping[str, str | bytes] | None = None,
    env: Mapping[str, str] | None = None,
    limits: SandboxLimits = SandboxLimits(),
    image: str | None = None,
) -> SandboxResult:
    """Run argv in a disposable, resource-limited Docker container.

    The container has no network, a read-only root filesystem, no capabilities,
    no-new-privileges, a non-root UID, bounded tmpfs mounts, and a read-only
    input mount. The image must already exist locally; no image pull is allowed.
    """
    if sys.platform != "linux":
        raise SandboxUnavailableError("The Docker sandbox is Linux-only")
    if not isinstance(argv, (list, tuple)) or not argv:
        raise SandboxInputError("argv must be a non-empty argument sequence")
    if (
        any(not isinstance(item, str) or "\x00" in item for item in argv)
        or not argv[0]
        or not argv[0].startswith("/")
        or len(argv) > 128
        or sum(len(item.encode("utf-8")) for item in argv) > 64 * 1024
    ):
        raise SandboxInputError("argv must contain a bounded absolute executable path and valid arguments")
    _validate_limits(limits)
    docker = _docker_path()
    resolved_image = _image_id(docker, image)

    child_env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": "/work",
        "LANG": "C.UTF-8",
    }
    if env:
        if len(env) > 32:
            raise SandboxInputError("Sandbox environment contains too many variables")
        for key, value in env.items():
            if (
                not isinstance(key, str)
                or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
                or not isinstance(value, str)
                or "\x00" in value
                or key in {"PATH", "HOME", "LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONHOME", "BASH_ENV", "ENV"}
                or re.search(r"(?:^|_)(?:API_)?(?:KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH)(?:_|$)", key, re.I)
            ):
                raise SandboxInputError("Sandbox environment contains an invalid, reserved, or secret-like variable")
            child_env[key] = value
        if sum(len(key.encode("utf-8")) + len(value.encode("utf-8")) for key, value in child_env.items()) > 32 * 1024:
            raise SandboxInputError("Sandbox environment exceeds the configured size limit")

    _cleanup_stale_sandbox_tempdirs()
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="research-os-sandbox-") as temporary:
        inputs = Path(temporary) / "input"
        inputs.mkdir()
        _prepare_inputs(inputs, input_files or {}, limits.input_bytes)

        cid_file = Path(temporary) / "container.id"
        container_argv = [
            "/usr/local/bin/python",
            "/opt/research-os-sandbox/supervisor.py",
            str(float(limits.wall_seconds)),
            "--",
            *argv,
        ]
        run_command = [
            docker, "run", "--rm",
            "--cidfile", str(cid_file),
            "--label", "research-os.sandbox.managed=true",
            "--network", "none",
            "--read-only",
            "--memory", str(limits.memory_bytes),
            "--memory-swap", str(limits.memory_bytes),
            "--cpus", str(limits.cpus),
            "--pids-limit", str(limits.max_processes),
            "--ulimit", f"cpu={limits.cpu_seconds}:{limits.cpu_seconds}",
            "--ulimit", f"fsize={limits.file_bytes}:{limits.file_bytes}",
            "--ulimit", f"nofile={limits.max_open_files}:{limits.max_open_files}",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true",
            "--user", "65534:65534",
            "--init",
            "--tmpfs", f"/tmp:rw,noexec,nosuid,nodev,size={limits.tmp_bytes},mode=1777",
            "--tmpfs", f"/work:rw,noexec,nosuid,nodev,size={limits.work_bytes},mode=1777",
            "--mount", f"type=bind,src={inputs},dst=/input,readonly",
            "--workdir", "/work",
        ]
        for key, value in child_env.items():
            run_command.extend(["--env", f"{key}={value}"])
        run_command.extend([resolved_image, *container_argv])

        stdout_data = bytearray()
        stderr_data = bytearray()
        output_truncated = False
        timed_out = False
        process = None
        selector = selectors.DefaultSelector()

        def kill_container() -> None:
            try:
                container_id = cid_file.read_text(encoding="ascii").strip()
            except OSError:
                return
            if re.fullmatch(r"[0-9a-f]{12,64}", container_id):
                _docker_kill(docker, container_id)

        try:
            process = subprocess.Popen(
                run_command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=True,
            )
            selector.register(process.stdout, selectors.EVENT_READ, stdout_data)
            selector.register(process.stderr, selectors.EVENT_READ, stderr_data)
            # The in-container supervisor owns the primary deadline. This
            # outer watchdog is a second line of defense.
            deadline = time.monotonic() + float(limits.wall_seconds) + 3.0
            container_killed = False

            while selector.get_map() or process.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 and process.poll() is None and not container_killed:
                    timed_out = True
                    container_killed = True
                    kill_container()
                events = selector.select(timeout=max(0.0, min(0.05, remaining)) if remaining > 0 else 0.05)
                for key, _ in events:
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                        continue
                    target = key.data
                    available = limits.output_bytes - len(target)
                    if available > 0:
                        target.extend(chunk[:available])
                    if len(chunk) > available and not container_killed:
                        output_truncated = True
                        container_killed = True
                        kill_container()

                if process.poll() is not None and not selector.get_map():
                    break

            process.wait(timeout=5)
            returncode = int(process.returncode)
            stderr_text = _read_text(stderr_data)
            # Exit code 124 is reserved by the in-container supervisor for timeout.
            timed_out = timed_out or returncode == 124
        except subprocess.TimeoutExpired:
            kill_container()
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            raise SandboxUnavailableError("Docker sandbox process did not stop after termination") from None
        finally:
            selector.close()
            if process is not None and process.poll() is None:
                kill_container()
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)

        return SandboxResult(
            returncode=returncode,
            stdout=_read_text(stdout_data),
            stderr=stderr_text,
            timed_out=timed_out,
            output_truncated=output_truncated,
            duration_seconds=max(0.0, time.monotonic() - started),
        )


def probe_sandbox(image: str | None = None) -> bool:
    """Exercise Docker daemon, image, cgroup limits, and container isolation."""
    try:
        result = run_sandboxed(
            ["/usr/local/bin/python", "-c", "print('sandbox-ready')"],
            limits=SandboxLimits(wall_seconds=5, cpu_seconds=3),
            image=image,
        )
    except (SandboxUnavailableError, SandboxInputError):
        return False
    return result.returncode == 0 and not result.timed_out and result.stdout.strip() == "sandbox-ready"
