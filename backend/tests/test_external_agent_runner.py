import threading
import time
from unittest.mock import Mock

import pytest

from app.external_agent_client import ExternalAgentClientError
from app.external_agent_runner import (
    _run_handler_with_heartbeat,
    deterministic_intake_handler,
    run_loop,
    run_once,
    _configured_handlers,
)


def _task(task_type="general_research"):
    return {
        "id": "task-123",
        "task_type": task_type,
        "objective": "Assess a claim",
        "context": {"source": "fixture"},
    }


def test_deterministic_handler_is_receipt_not_scientific_assessment():
    first = deterministic_intake_handler(_task())
    second = deterministic_intake_handler(_task())
    assert first == second
    assert first["mode"] == "deterministic_intake_only"
    assert first["scientific_assessment"] == "not_performed"
    assert first["provider_calls"] == 0
    assert len(first["input_sha256"]) == 64
    assert "Assess a claim" not in repr(first)
    hostile = _task()
    hostile["objective"] = "__import__('os').system('touch /tmp/agent-runner-pwned')"
    receipt = deterministic_intake_handler(hostile)
    assert receipt["scientific_assessment"] == "not_performed"
    assert hostile["objective"] not in repr(receipt)


def test_runner_claims_heartbeats_and_submits_result():
    client = Mock()
    client.claim_task.return_value = _task()
    outcome = run_once(client, handlers={"general_research": deterministic_intake_handler})
    assert outcome == "succeeded"
    client.heartbeat.assert_called_once_with("task-123", lease_seconds=120)
    submitted = client.submit_result.call_args
    assert submitted.args[0] == "task-123"
    assert submitted.kwargs["status"] == "succeeded"
    assert submitted.args[1]["provider_calls"] == 0


def test_runner_fails_closed_when_no_real_handler_is_registered():
    client = Mock()
    client.claim_task.return_value = _task()
    assert run_once(client) == "failed"
    client.submit_result.assert_called_once_with(
        "task-123", {"provider_calls": 0}, status="failed",
        error_code="unsupported_local_handler",
    )


def test_runner_reports_unsupported_handler_without_executing_task():
    client = Mock()
    client.claim_task.return_value = _task("unexpected_task")
    assert run_once(client, handlers={}) == "failed"
    client.submit_result.assert_called_once_with(
        "task-123", {"provider_calls": 0}, status="failed",
        error_code="unsupported_local_handler",
    )


def test_runner_sanitizes_handler_failure():
    client = Mock()
    client.claim_task.return_value = _task()

    def broken(_task):
        raise RuntimeError("sensitive task content must not be copied")

    assert run_once(client, handlers={"general_research": broken}) == "failed"
    call = client.submit_result.call_args
    assert call.args[1] == {"provider_calls": 0}
    assert call.kwargs["error_code"] == "local_handler_error"
    assert "sensitive task content" not in repr(call)


def test_runner_does_not_claim_failed_task_on_transport_error():
    client = Mock()
    client.claim_task.return_value = _task()
    client.heartbeat.side_effect = ExternalAgentClientError("unavailable")
    with pytest.raises(ExternalAgentClientError):
        run_once(client)
    client.submit_result.assert_not_called()


def test_run_loop_stops_after_configured_number_of_tasks():
    client = Mock()
    client.claim_task.side_effect = [_task(), _task(), None]
    completed = run_loop(client, max_tasks=2, poll_seconds=0.25)
    assert completed == 2
    assert client.claim_task.call_count == 2



def test_run_loop_stops_after_post_claim_transport_failure():
    client = Mock()
    client.claim_task.side_effect = [_task(), _task()]
    client.heartbeat.side_effect = ExternalAgentClientError("heartbeat unavailable")

    with pytest.raises(ExternalAgentClientError, match="ambiguous API failure"):
        run_loop(client, max_tasks=1, max_runtime_seconds=1)

    assert client.claim_task.call_count == 1
    client.submit_result.assert_not_called()



def test_run_loop_stops_after_ambiguous_claim_transport_failure():
    client = Mock()
    client.claim_task.side_effect = ExternalAgentClientError("response lost")

    with pytest.raises(ExternalAgentClientError, match="ambiguous API failure"):
        run_loop(client, max_tasks=3, max_runtime_seconds=10)

    assert client.claim_task.call_count == 1


def test_run_loop_validates_poll_interval_and_finite_limits():
    client = Mock()
    with pytest.raises(ValueError):
        run_loop(client, poll_seconds=0.1)
    with pytest.raises(ValueError):
        run_loop(client, max_tasks=0)
    with pytest.raises(ValueError):
        run_loop(client, max_tasks=1.5)
    with pytest.raises(ValueError):
        run_loop(client, max_tasks=10_001)
    with pytest.raises(ValueError):
        run_loop(client, max_runtime_seconds=0)
    with pytest.raises(ValueError):
        run_loop(client, max_runtime_seconds=float("nan"))
    with pytest.raises(ValueError):
        run_loop(client, max_runtime_seconds=86_401)


def test_run_loop_stops_at_wall_clock_deadline(monkeypatch):
    client = Mock()
    client.claim_task.return_value = None
    clock = {"now": 0.0}

    monkeypatch.setattr("app.external_agent_runner.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr(
        "app.external_agent_runner.time.sleep",
        lambda seconds: clock.__setitem__("now", clock["now"] + seconds),
    )
    completed = run_loop(
        client, max_tasks=100, max_runtime_seconds=1, poll_seconds=0.25
    )
    assert completed == 0
    assert client.claim_task.call_count == 4


def test_run_loop_clamps_idle_sleep_to_remaining_runtime(monkeypatch):
    client = Mock()
    client.claim_task.return_value = None
    clock = {"now": 0.0}
    sleeps = []

    monkeypatch.setattr("app.external_agent_runner.time.monotonic", lambda: clock["now"])

    def advance(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr("app.external_agent_runner.time.sleep", advance)
    completed = run_loop(
        client, max_tasks=100, max_runtime_seconds=1, poll_seconds=60
    )
    assert completed == 0
    assert client.claim_task.call_count == 1
    assert sleeps == [1]
    assert clock["now"] == 1



def test_runner_renews_lease_while_handler_is_running():
    client = Mock()
    started = threading.Event()
    finished = threading.Event()

    def slow_handler(task):
        started.set()
        time.sleep(0.18)
        finished.set()
        return {"done": True}

    result = _run_handler_with_heartbeat(
        client, "task-heartbeat", slow_handler, _task(),
        lease_seconds=15, heartbeat_interval=0.1,
    )
    assert result == {"done": True}
    assert started.is_set() and finished.is_set()
    assert client.heartbeat.call_count >= 1
    assert all(call.kwargs["lease_seconds"] == 15 for call in client.heartbeat.call_args_list)


def test_cooperative_handler_stops_when_lease_renewal_fails():
    client = Mock()
    client.claim_task.return_value = _task()
    handler_observed_cancellation = threading.Event()
    heartbeat_calls = 0

    def fail_after_initial_heartbeat(task_id, lease_seconds):
        nonlocal heartbeat_calls
        heartbeat_calls += 1
        if heartbeat_calls > 1:
            raise ExternalAgentClientError("lease expired")

    client.heartbeat.side_effect = fail_after_initial_heartbeat

    def cooperative_handler(task):
        assert not task.cancellation_requested
        while not task.wait_for_cancellation(0.01):
            pass
        handler_observed_cancellation.set()
        return {"should_not_be_submitted": True}

    with pytest.raises(ExternalAgentClientError):
        run_once(
            client,
            handlers={"general_research": cooperative_handler},
            lease_seconds=15,
            heartbeat_interval=0.1,
        )

    assert handler_observed_cancellation.is_set()
    client.submit_result.assert_not_called()


def test_runner_does_not_submit_success_after_heartbeat_failure():
    client = Mock()
    client.claim_task.return_value = _task()
    heartbeat_started = threading.Event()

    def fail_heartbeat(task_id, lease_seconds):
        if not heartbeat_started.is_set():
            heartbeat_started.set()
            return
        raise ExternalAgentClientError("lease expired")

    client.heartbeat.side_effect = fail_heartbeat

    def waits_for_heartbeat(_task):
        deadline = time.monotonic() + 1
        while not heartbeat_started.is_set() and time.monotonic() < deadline:
            time.sleep(0.005)
        time.sleep(0.18)
        return {"should_not_be_submitted": True}

    with pytest.raises(ExternalAgentClientError):
        run_once(
            client,
            handlers={"general_research": waits_for_heartbeat},
            lease_seconds=15,
            heartbeat_interval=0.1,
        )
    client.submit_result.assert_not_called()


def test_runner_prefers_private_token_file(monkeypatch, tmp_path):
    from app.external_agent_runner import _load_agent_token

    token = "ros_ext_" + "c" * 43
    token_file = tmp_path / "external-agent.token"
    token_file.write_text(token + "\n", encoding="ascii")
    token_file.chmod(0o600)
    monkeypatch.setenv("RESEARCH_OS_AGENT_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("RESEARCH_OS_AGENT_TOKEN", raising=False)
    assert _load_agent_token() == token


def test_runner_rejects_group_or_world_readable_token_file(monkeypatch, tmp_path):
    from app.external_agent_runner import _load_agent_token

    token_file = tmp_path / "external-agent.token"
    token_file.write_text("ros_ext_" + "c" * 43, encoding="ascii")
    token_file.chmod(0o644)
    monkeypatch.setenv("RESEARCH_OS_AGENT_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("RESEARCH_OS_AGENT_TOKEN", raising=False)
    with pytest.raises(ValueError, match="mode 0600"):
        _load_agent_token()


def test_runner_rejects_symlinked_token_file(monkeypatch, tmp_path):
    from app.external_agent_runner import _load_agent_token

    real = tmp_path / "real.token"
    real.write_text("ros_ext_" + "c" * 43, encoding="ascii")
    real.chmod(0o600)
    link = tmp_path / "linked.token"
    link.symlink_to(real)
    monkeypatch.setenv("RESEARCH_OS_AGENT_TOKEN_FILE", str(link))
    monkeypatch.delenv("RESEARCH_OS_AGENT_TOKEN", raising=False)
    with pytest.raises(ValueError, match="securely permissioned"):
        _load_agent_token()


def test_runner_rejects_ambiguous_token_sources(monkeypatch, tmp_path):
    from app.external_agent_runner import _load_agent_token

    token_file = tmp_path / "external-agent.token"
    token_file.write_text("ros_ext_" + "c" * 43, encoding="ascii")
    token_file.chmod(0o600)
    monkeypatch.setenv("RESEARCH_OS_AGENT_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("RESEARCH_OS_AGENT_TOKEN", "ros_ext_" + "d" * 43)
    with pytest.raises(ValueError, match="do not also set"):
        _load_agent_token()



def test_sandboxed_handlers_are_disabled_by_default(monkeypatch):
    monkeypatch.delenv("RESEARCH_OS_ENABLE_DOCKER_SANDBOX", raising=False)
    monkeypatch.delenv("RESEARCH_OS_ENABLE_RECEIPT_HANDLER", raising=False)
    monkeypatch.delenv("RESEARCH_OS_SANDBOX_IMAGE", raising=False)
    monkeypatch.delenv("RESEARCH_OS_SANDBOX_WORKER_COMMANDS", raising=False)
    assert _configured_handlers() == {}


def test_sandbox_configuration_requires_explicit_enable_flag(monkeypatch):
    monkeypatch.setenv("RESEARCH_OS_SANDBOX_IMAGE", "sha256:" + "a" * 64)
    monkeypatch.setenv(
        "RESEARCH_OS_SANDBOX_WORKER_COMMANDS",
        '{"general_research":["/worker"]}',
    )
    monkeypatch.delenv("RESEARCH_OS_ENABLE_DOCKER_SANDBOX", raising=False)
    with pytest.raises(ValueError, match="not enabled"):
        _configured_handlers()


def test_sandbox_configuration_builds_only_operator_allowlisted_handlers(monkeypatch):
    from app.agent_sandbox import SandboxedHandler

    monkeypatch.setenv("RESEARCH_OS_ENABLE_DOCKER_SANDBOX", "1")
    monkeypatch.delenv("RESEARCH_OS_ENABLE_RECEIPT_HANDLER", raising=False)
    monkeypatch.setenv("RESEARCH_OS_SANDBOX_IMAGE", "sha256:" + "a" * 64)
    monkeypatch.setenv(
        "RESEARCH_OS_SANDBOX_WORKER_COMMANDS",
        '{"general_research":["/opt/worker"],"research_design":["/opt/design-worker"]}',
    )
    handlers = _configured_handlers()
    assert set(handlers) == {"general_research", "research_design"}
    assert all(isinstance(handler, SandboxedHandler) for handler in handlers.values())
    assert handlers["general_research"].worker_id == "general_research"


@pytest.mark.parametrize("commands", [
    '["/worker"]',
    '{"task_supplied":["/worker"]}',
    '{"general_research":" /worker "}',
    '{"general_research":[]}',
    'not-json',
])
def test_sandbox_configuration_rejects_invalid_or_unapproved_commands(monkeypatch, commands):
    monkeypatch.setenv("RESEARCH_OS_ENABLE_DOCKER_SANDBOX", "1")
    monkeypatch.delenv("RESEARCH_OS_ENABLE_RECEIPT_HANDLER", raising=False)
    monkeypatch.setenv("RESEARCH_OS_SANDBOX_IMAGE", "sha256:" + "a" * 64)
    monkeypatch.setenv("RESEARCH_OS_SANDBOX_WORKER_COMMANDS", commands)
    with pytest.raises(ValueError):
        _configured_handlers()


def test_sandbox_and_receipt_test_handler_cannot_be_enabled_together(monkeypatch):
    monkeypatch.setenv("RESEARCH_OS_ENABLE_DOCKER_SANDBOX", "1")
    monkeypatch.setenv("RESEARCH_OS_ENABLE_RECEIPT_HANDLER", "1")
    monkeypatch.setenv("RESEARCH_OS_SANDBOX_IMAGE", "sha256:" + "a" * 64)
    monkeypatch.setenv("RESEARCH_OS_SANDBOX_WORKER_COMMANDS", '{"general_research":["/worker"]}')
    with pytest.raises(ValueError, match="cannot be enabled together"):
        _configured_handlers()
