import pytest
from subprocess import CompletedProcess

from app.agent_sandbox import DockerSandbox, SandboxError, SandboxTerminationUnconfirmed, SandboxedHandler
from app.external_agent_client import ExternalAgentClientError


def _sandbox(**kwargs):
    defaults = {
        "image": "sha256:" + "a" * 64,
        "worker_commands": {"research": ("/usr/local/bin/python", "-I", "/opt/worker.py")},
        "docker_binary": "/usr/bin/docker",
    }
    defaults.update(kwargs)
    return DockerSandbox(**defaults)


def test_sandbox_requires_immutable_image_reference():
    with pytest.raises(ValueError, match="immutable SHA-256"):
        _sandbox(image="python:3.12-slim")


def test_sandbox_requires_absolute_allowlisted_worker_command():
    with pytest.raises(ValueError, match="absolute path"):
        _sandbox(worker_commands={"research": ("python", "-c", "print(1)")})


def test_sandbox_rejects_unknown_worker_before_any_execution():
    sandbox = _sandbox()
    with pytest.raises(SandboxError, match="registered for this task type"):
        sandbox.run("task_supplied_command", {"objective": "no"})


def test_sandbox_rejects_out_of_range_resource_limits():
    with pytest.raises(ValueError, match="memory_bytes"):
        _sandbox(memory_bytes=1024)
    with pytest.raises(ValueError, match="pids_limit"):
        _sandbox(pids_limit=1000)
    with pytest.raises(ValueError, match="timeout_seconds"):
        _sandbox(timeout_seconds=301)


def test_sandboxed_handler_only_passes_task_data_and_cancellation():
    class FakeSandbox:
        worker_commands = {"research": ("/worker",)}

        def run(self, worker_id, payload, *, cancelled=None):
            assert worker_id == "research"
            assert payload == {"objective": "test"}
            assert cancelled is None
            return {"ok": True}

    handler = SandboxedHandler(FakeSandbox(), "research")
    assert handler({"objective": "test"}) == {"ok": True}


def test_sandboxed_handler_propagates_cooperative_cancellation():
    class FakeTask(dict):
        @property
        def cancellation_requested(self):
            return True

    class FakeSandbox:
        worker_commands = {"research": ("/worker",)}

        def run(self, worker_id, payload, *, cancelled=None):
            assert cancelled is not None and cancelled()
            return {"ok": True}

    handler = SandboxedHandler(FakeSandbox(), "research")
    assert handler(FakeTask(objective="test")) == {"ok": True}


def test_unconfirmed_container_termination_requires_owner_reconciliation():
    assert issubclass(SandboxTerminationUnconfirmed, ExternalAgentClientError)


def test_unconfirmed_container_termination_fails_closed(monkeypatch):
    sandbox = _sandbox()

    def unavailable(*args, **kwargs):
        return CompletedProcess(args=args, returncode=1, stdout="", stderr="daemon unavailable")

    monkeypatch.setattr(sandbox, "_docker", unavailable)
    assert sandbox._stop_container("research-os-agent-test", None) is False
    with pytest.raises(SandboxTerminationUnconfirmed):
        sandbox._terminate_or_raise("research-os-agent-test", None)


def test_sandbox_fails_closed_without_docker(monkeypatch):
    monkeypatch.setattr("app.agent_sandbox.shutil.which", lambda _name: None)
    sandbox = DockerSandbox(
        image="sha256:" + "b" * 64,
        worker_commands={"research": ("/usr/local/bin/python", "/worker.py")},
    )
    from app.agent_sandbox import SandboxUnavailable
    with pytest.raises(SandboxUnavailable, match="unavailable"):
        sandbox.run("research", {"objective": "test"})


def test_sandbox_requires_container_removal_not_only_stopped_state(monkeypatch):
    sandbox = _sandbox()

    def stopped_but_present(*args, **kwargs):
        if args[0] == "inspect":
            return CompletedProcess(args=args, returncode=0, stdout="false\\n", stderr="")
        if args[0] == "ps":
            return CompletedProcess(args=args, returncode=0, stdout="research-os-agent-test\\n", stderr="")
        return CompletedProcess(args=args, returncode=1, stdout="", stderr="not removed")

    monkeypatch.setattr(sandbox, "_docker", stopped_but_present)
    assert sandbox._stop_container("research-os-agent-test", None) is False
    with pytest.raises(SandboxTerminationUnconfirmed):
        sandbox._terminate_or_raise("research-os-agent-test", None)
