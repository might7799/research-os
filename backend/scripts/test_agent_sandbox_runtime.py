#!/usr/bin/env python3
"""Build and exercise DockerSandbox against a disposable test-only worker image."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.agent_sandbox import DockerSandbox, SandboxCancelled, SandboxOutputLimit, SandboxTimeout  # noqa: E402

TAG = "research-os-agent-sandbox-probe:ci"
WORKER = ("/usr/local/bin/python", "-I", "/opt/research-os/worker.py")


def main() -> int:
    build = subprocess.run(
        ["docker", "build", "--pull", "-f", "backend/tests/fixtures/agent-sandbox.Dockerfile", "-t", TAG, "backend/tests/fixtures"],
        cwd=ROOT, text=True, capture_output=True, timeout=180, check=False,
    )
    if build.returncode:
        raise RuntimeError(f"sandbox test image build failed: {build.stderr[-3000:]}")
    image = subprocess.check_output(
        ["docker", "image", "inspect", TAG, "--format", "{{.Id}}"], text=True, timeout=10
    ).strip()

    sandbox = DockerSandbox(image=image, worker_commands={"fixture": WORKER}, timeout_seconds=15)
    host_marker = Path(tempfile.gettempdir()) / f"research-os-sandbox-host-{uuid.uuid4().hex}"
    host_marker.write_text("host-only")
    sandbox_marker = Path(tempfile.gettempdir()) / f"research-os-sandbox-private-{uuid.uuid4().hex}"
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("0.0.0.0", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    os.environ["RESEARCH_OS_SANDBOX_HOST_SENTINEL"] = "must-not-enter-container"
    try:
        result = sandbox.run("fixture", {
            "mode": "probe", "echo": "sandbox-ok",
            "host_marker": str(host_marker), "marker_name": sandbox_marker.name, "port": port,
        })
    finally:
        listener.close()

    assert result["echo"] == "sandbox-ok"
    assert result["host_marker_visible"] is False
    assert result["tmp_write_allowed"] is True
    assert result["host_network_reachable"] is False
    assert result["cap_eff"] == "0000000000000000"
    assert result["no_new_privs"] == "1"
    assert result["root_read_only"] is True
    assert result["memory_max"] == str(256 * 1024 * 1024)
    quota, period = (int(value) for value in result["cpu_max"].split())
    assert period > 0 and 0 < quota <= period // 2
    assert result["pids_max"] == "64"
    assert result["host_environment_sentinel"] is None
    host_namespaces = {name: os.readlink(f"/proc/self/ns/{name}") for name in result["namespaces"]}
    assert all(result["namespaces"][name] != host_namespaces[name] for name in result["namespaces"])
    assert host_marker.exists()
    assert not sandbox_marker.exists()
    host_marker.unlink(missing_ok=True)

    timed = DockerSandbox(image=image, worker_commands={"fixture": WORKER}, timeout_seconds=1)
    try:
        timed.run("fixture", {"mode": "sleep", "seconds": 30})
    except SandboxTimeout:
        pass
    else:
        raise AssertionError("sandbox did not enforce its wall-clock deadline")

    blocked_input = DockerSandbox(
        image=image,
        worker_commands={"blocked": (*WORKER, "no-read")},
        timeout_seconds=1,
        max_input_bytes=64 * 1024,
    )
    try:
        blocked_input.run("blocked", {"objective": "x" * (64 * 1024 - 32)})
    except SandboxTimeout:
        pass
    else:
        raise AssertionError("a worker that does not consume stdin bypassed the deadline")

    bounded = DockerSandbox(
        image=image, worker_commands={"fixture": WORKER},
        timeout_seconds=10, max_output_bytes=1024,
    )
    try:
        bounded.run("fixture", {"mode": "flood", "bytes": 100_000})
    except SandboxOutputLimit:
        pass
    else:
        raise AssertionError("sandbox did not enforce its output limit")

    split_bounded = DockerSandbox(
        image=image, worker_commands={"fixture": WORKER},
        timeout_seconds=10, max_output_bytes=1024,
    )
    try:
        split_bounded.run("fixture", {"mode": "flood-split", "bytes": 1500})
    except SandboxOutputLimit:
        pass
    else:
        raise AssertionError("sandbox did not enforce the combined stdout/stderr output limit")

    cancelled = threading.Event()
    errors: list[BaseException] = []

    def run_cancellable():
        try:
            sandbox.run("fixture", {"mode": "sleep", "seconds": 30}, cancelled=cancelled.is_set)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=run_cancellable)
    thread.start()
    thread.join(timeout=1)
    cancelled.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert errors and isinstance(errors[0], SandboxCancelled)

    print("DockerSandbox integration passed: namespaces, filesystem, network, cgroups, capabilities, timeout, combined output cap, cancellation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
