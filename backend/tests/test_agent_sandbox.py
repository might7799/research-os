import json
import subprocess
import sys
import time

import pytest

from app.agent_sandbox import (
    DockerSandbox,
    SandboxCancelled,
    SandboxError,
    SandboxOutputLimit,
    SandboxTimeout,
    SandboxUnavailable,
)


IMAGE = "registry.example/research-worker@sha256:" + "a" * 64
COMMANDS = {"general_research": ["/usr/bin/python3", "-c", "worker"]}


def _sandbox(**overrides):
    options = {
        "image": IMAGE,
        "worker_commands": COMMANDS,
        "docker_binary": "/usr/bin/docker",
        "max_input_bytes": 1024,
        "max_output_bytes": 128,
    }
    options.update(overrides)
    return DockerSandbox(**options)


def _fake_docker(monkeypatch, sandbox):
    calls = []

    def docker(*args, timeout=5.0):
        calls.append(args)
        if args[:1] == ("version",):
            return subprocess.CompletedProcess(args, 0, "27.0\n", "")
        if args[:2] == ("image", "inspect"):
            return subprocess.CompletedProcess(args, 0, "sha256:" + "a" * 64, "")
        if args[:1] == ("inspect",):
            return subprocess.CompletedProcess(args, 0, "false\n", "")
        if args[:1] == ("ps",):
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(sandbox, "_docker", docker)
    return calls


def _run_local_worker_as_container(monkeypatch, script):
    real_popen = subprocess.Popen
    captured = {}

    def fake_popen(_docker_args, **kwargs):
        captured["docker_args"] = list(_docker_args)
        return real_popen([sys.executable, "-c", script], **kwargs)

    monkeypatch.setattr("app.agent_sandbox.subprocess.Popen", fake_popen)
    return captured


def test_sandbox_requires_immutable_image_and_allowlisted_absolute_commands():
    with pytest.raises(ValueError, match="immutable SHA-256"):
        DockerSandbox(image="latest", worker_commands=COMMANDS, docker_binary="/docker")
    with pytest.raises(ValueError, match="absolute path"):
        DockerSandbox(
            image=IMAGE,
            worker_commands={"general_research": ["python", "-c", "pass"]},
            docker_binary="/docker",
        )
    with pytest.raises(ValueError, match="worker identifier"):
        DockerSandbox(
            image=IMAGE,
            worker_commands={"../escape": ["/worker"]},
            docker_binary="/docker",
        )


def test_sandbox_fails_closed_without_docker_and_never_falls_back(monkeypatch):
    monkeypatch.setattr("app.agent_sandbox.shutil.which", lambda _binary: None)
    sandbox = _sandbox(docker_binary=None)
    with pytest.raises(SandboxUnavailable, match="refusing in-process fallback"):
        sandbox.run("general_research", {"objective": "test"})


def test_sandbox_rejects_unknown_worker_oversized_input_and_pre_cancelled_task(monkeypatch):
    sandbox = _sandbox()
    with pytest.raises(SandboxError, match="No sandbox worker"):
        sandbox.run("unregistered", {})
    with pytest.raises(SandboxError, match="input exceeded"):
        sandbox.run("general_research", {"text": "x" * 2048})
    with pytest.raises(SandboxCancelled, match="cancelled before launch"):
        sandbox.run("general_research", {}, cancelled=lambda: True)


def test_sandbox_runs_worker_with_restricted_container_flags(monkeypatch):
    sandbox = _sandbox()
    docker_calls = _fake_docker(monkeypatch, sandbox)
    captured = _run_local_worker_as_container(
        monkeypatch,
        "import json,sys; sys.stdin.buffer.read(); sys.stdout.write(json.dumps({'ok': True}))",
    )

    result = sandbox.run("general_research", {"objective": "bounded test"})

    assert result == {"ok": True}
    args = captured["docker_args"]
    for required in (
        "--pull=never", "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true", "--pids-limit", "64",
        "--memory-swap", str(sandbox.memory_bytes), "--user", "65534:65534",
    ):
        assert required in args
    assert any(call[:1] == ("inspect",) for call in docker_calls)
    assert any(call[:1] == ("ps",) for call in docker_calls)


def test_sandbox_enforces_combined_stdout_stderr_limit(monkeypatch):
    sandbox = _sandbox(max_output_bytes=32)
    _fake_docker(monkeypatch, sandbox)
    _run_local_worker_as_container(
        monkeypatch,
        "import sys; sys.stdin.buffer.read(); sys.stdout.write('x' * 40); sys.stderr.write('y' * 40)",
    )

    with pytest.raises(SandboxOutputLimit):
        sandbox.run("general_research", {"objective": "output test"})


def test_sandbox_cancels_running_worker_and_confirms_termination(monkeypatch):
    sandbox = _sandbox(timeout_seconds=10)
    _fake_docker(monkeypatch, sandbox)
    _run_local_worker_as_container(
        monkeypatch,
        "import sys,time; sys.stdin.buffer.read(); time.sleep(30)",
    )
    started = time.monotonic()

    with pytest.raises(SandboxCancelled):
        sandbox.run(
            "general_research",
            {"objective": "cancellation test"},
            cancelled=lambda: time.monotonic() - started > 0.25,
        )


def test_sandbox_enforces_execution_deadline(monkeypatch):
    sandbox = _sandbox(timeout_seconds=1)
    _fake_docker(monkeypatch, sandbox)
    _run_local_worker_as_container(
        monkeypatch,
        "import sys,time; sys.stdin.buffer.read(); time.sleep(30)",
    )

    with pytest.raises(SandboxTimeout):
        sandbox.run("general_research", {"objective": "deadline test"})
