"""Standalone, bounded runner for owner-managed external-agent tasks.

This reference runner executes only explicitly registered local handlers. It
ships with a deterministic intake handler; it does not perform research,
execute task-supplied code, or call an AI provider.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import signal
import stat
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from app.external_agent_client import ExternalAgentClient, ExternalAgentClientError
from app.agent_sandbox import DockerSandbox, SandboxedHandler

LOGGER = logging.getLogger("research_os.external_agent_runner")
Handler = Callable[[dict[str, Any]], dict[str, Any]]


class AgentTaskContext(dict):
    """Task payload with a cooperative cancellation signal for trusted handlers."""

    def __init__(self, task: dict[str, Any], cancellation_event: threading.Event):
        super().__init__(task)
        self._cancellation_event = cancellation_event

    @property
    def cancellation_requested(self) -> bool:
        return self._cancellation_event.is_set()

    def wait_for_cancellation(self, timeout: float | None = None) -> bool:
        """Wait until lease renewal fails; useful for interruptible handler loops."""
        return self._cancellation_event.wait(timeout)

    def raise_if_cancelled(self) -> None:
        if self.cancellation_requested:
            raise ExternalAgentClientError("Task processing cancelled after lease renewal failure")




def _load_agent_token() -> str:
    """Prefer a private credential file; retain env support for legacy clients."""
    token_path = os.environ.get("RESEARCH_OS_AGENT_TOKEN_FILE", "").strip()
    env_token = os.environ.get("RESEARCH_OS_AGENT_TOKEN", "")
    if token_path:
        if env_token or not os.path.isabs(token_path):
            raise ValueError("Configure one absolute token-file path and do not also set the token environment variable")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            descriptor = os.open(token_path, flags)
            try:
                metadata = os.fstat(descriptor)
                if (not stat.S_ISREG(metadata.st_mode)
                        or metadata.st_uid != os.geteuid()
                        or metadata.st_mode & 0o077):
                    raise ValueError("Token file must be a regular file owned by the runner user with mode 0600 or stricter")
                raw = os.read(descriptor, 257)
                if len(raw) > 256:
                    raise ValueError("Token file exceeds the allowed size")
                token = raw.decode("ascii").strip()
            finally:
                os.close(descriptor)
        except (OSError, UnicodeError):
            raise ValueError("Token file is unavailable or not securely permissioned") from None
        if not token:
            raise ValueError("Token file is empty")
        return token
    return env_token


def deterministic_intake_handler(task: dict[str, Any]) -> dict[str, Any]:
    """Return a receipt, not a scientific answer or execution of user content."""
    canonical = json.dumps(
        {
            "task_type": task.get("task_type"),
            "objective": task.get("objective"),
            "context": task.get("context", {}),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "runner": "research-os-reference-runner",
        "mode": "deterministic_intake_only",
        "task_type": task.get("task_type"),
        "input_sha256": hashlib.sha256(canonical).hexdigest(),
        "scientific_assessment": "not_performed",
        "provider_calls": 0,
    }


# No research task is considered complete until a real local handler is
# explicitly registered. The receipt-only fixture is opt-in for protocol tests.
DEFAULT_HANDLERS: dict[str, Handler] = {}
RECEIPT_ONLY_HANDLERS: dict[str, Handler] = {
    "general_research": deterministic_intake_handler,
    "research_design": deterministic_intake_handler,
    "evidence_assessment": deterministic_intake_handler,
}


SANDBOX_TASK_TYPES = frozenset({
    "general_research",
    "research_design",
    "evidence_assessment",
})


def _environment_flag(name: str) -> bool:
    value = os.getenv(name, "0").strip().lower()
    if value in {"1", "true", "yes"}:
        return True
    if value in {"0", "false", "no", ""}:
        return False
    raise ValueError(f"{name} must be set to 0 or 1")


def _configured_handlers() -> dict[str, Handler]:
    """Build handlers only from explicit operator configuration.

    Task payloads select a task type but never provide image names, executable
    paths, or command arguments. The sandbox stays disabled by default.
    """
    sandbox_enabled = _environment_flag("RESEARCH_OS_ENABLE_DOCKER_SANDBOX")
    receipt_enabled = _environment_flag("RESEARCH_OS_ENABLE_RECEIPT_HANDLER")
    image = os.getenv("RESEARCH_OS_SANDBOX_IMAGE", "").strip()
    commands_json = os.getenv("RESEARCH_OS_SANDBOX_WORKER_COMMANDS", "").strip()

    if sandbox_enabled and receipt_enabled:
        raise ValueError("Docker sandbox and receipt-only test handlers cannot be enabled together")
    if not sandbox_enabled:
        if image or commands_json:
            raise ValueError("Sandbox image/commands are configured but RESEARCH_OS_ENABLE_DOCKER_SANDBOX is not enabled")
        return RECEIPT_ONLY_HANDLERS if receipt_enabled else DEFAULT_HANDLERS
    if not image or not commands_json:
        raise ValueError("Docker sandbox requires RESEARCH_OS_SANDBOX_IMAGE and RESEARCH_OS_SANDBOX_WORKER_COMMANDS")

    try:
        raw_commands = json.loads(commands_json)
    except json.JSONDecodeError:
        raise ValueError("RESEARCH_OS_SANDBOX_WORKER_COMMANDS must be valid JSON") from None
    if not isinstance(raw_commands, dict) or not raw_commands:
        raise ValueError("Sandbox worker commands must be a non-empty JSON object")
    if set(raw_commands) - SANDBOX_TASK_TYPES:
        raise ValueError("Sandbox worker commands contain an unsupported task type")
    if any(not isinstance(command, list) or not command for command in raw_commands.values()):
        raise ValueError("Each sandbox worker command must be a non-empty JSON argument array")

    sandbox = DockerSandbox(image=image, worker_commands=raw_commands)
    return {
        task_type: SandboxedHandler(sandbox, task_type)
        for task_type in raw_commands
    }


def _run_handler_with_heartbeat(
    client: ExternalAgentClient,
    task_id: str,
    handler: Handler,
    task: dict[str, Any],
    *,
    lease_seconds: int,
    heartbeat_interval: float,
) -> dict[str, Any]:
    """Keep a claimed lease alive while a trusted local handler is running."""
    if not 1 <= lease_seconds <= 300:
        raise ValueError("lease_seconds must be between 1 and 300")
    if not 0.1 <= heartbeat_interval < lease_seconds:
        raise ValueError("heartbeat_interval must be positive and shorter than the lease")

    stop = threading.Event()
    heartbeat_failed = threading.Event()
    heartbeat_thread_error: list[Exception] = []

    def renew_lease() -> None:
        while not stop.wait(heartbeat_interval):
            try:
                client.heartbeat(task_id, lease_seconds=lease_seconds)
            except Exception as exc:
                heartbeat_thread_error.append(exc)
                heartbeat_failed.set()
                stop.set()
                return

    thread = threading.Thread(
        target=renew_lease,
        name=f"external-agent-heartbeat-{task_id[:8]}",
        daemon=True,
    )
    thread.start()
    handler_error: Exception | None = None
    result: dict[str, Any] | None = None
    try:
        result = handler(AgentTaskContext(task, heartbeat_failed))
    except Exception as exc:
        handler_error = exc
    finally:
        stop.set()
        thread.join(timeout=max(1.0, heartbeat_interval + 0.5))

    if thread.is_alive():
        raise ExternalAgentClientError("Lease heartbeat thread did not stop safely")
    if heartbeat_failed.is_set():
        error = heartbeat_thread_error[0]
        raise ExternalAgentClientError(
            f"Lease renewal failed ({type(error).__name__}); task state requires reconciliation"
        ) from None
    if handler_error is not None:
        raise handler_error
    if not isinstance(result, dict):
        raise TypeError("Local handler must return a dictionary")
    return result


def run_once(
    client: ExternalAgentClient,
    handlers: dict[str, Handler] | None = None,
    *,
    lease_seconds: int = 120,
    heartbeat_interval: float = 30.0,
) -> str:
    """Claim and process at most one task; return idle/succeeded/failed."""
    task = client.claim_task()
    if task is None:
        return "idle"

    task_id = task.get("id")
    task_type = task.get("task_type")
    if not isinstance(task_id, str) or not task_id:
        raise RuntimeError("Claim endpoint returned a task without a valid id")

    selected = DEFAULT_HANDLERS if handlers is None else handlers
    handler = selected.get(task_type)
    try:
        # Prove the lease is active immediately before local work.
        client.heartbeat(task_id, lease_seconds=lease_seconds)
        if handler is None:
            client.submit_result(
                task_id, {"provider_calls": 0}, status="failed",
                error_code="unsupported_local_handler",
            )
            return "failed"
        result = _run_handler_with_heartbeat(
            client, task_id, handler, task,
            lease_seconds=lease_seconds,
            heartbeat_interval=heartbeat_interval,
        )
        client.submit_result(task_id, result, status="succeeded")
        return "succeeded"
    except ExternalAgentClientError as exc:
        # Transport/auth failures are intentionally not converted into task
        # failures: the server may have accepted a prior request already.
        LOGGER.error("External-agent API operation failed; task state requires reconciliation (error_type=%s)", type(exc).__name__)
        raise
    except Exception as exc:
        LOGGER.error("Local task handler failed; submitting a sanitized failure (error_type=%s)", type(exc).__name__)
        client.submit_result(
            task_id, {"provider_calls": 0}, status="failed",
            error_code="local_handler_error",
        )
        return "failed"


def run_loop(
    client: ExternalAgentClient,
    *,
    poll_seconds: float = 2.0,
    max_tasks: int = 1,
    max_runtime_seconds: float = 3600.0,
    stop_requested: Callable[[], bool] = lambda: False,
    handlers: dict[str, Handler] | None = None,
) -> int:
    """Poll within mandatory limits; ambiguous API errors stop further claims."""
    try:
        poll_seconds = float(poll_seconds)
        runtime_limit = float(max_runtime_seconds)
    except (TypeError, ValueError):
        raise ValueError("poll and runtime limits must be numeric") from None
    if not math.isfinite(poll_seconds) or not 0.25 <= poll_seconds <= 60:
        raise ValueError("poll_seconds must be finite and between 0.25 and 60")
    if isinstance(max_tasks, bool) or not isinstance(max_tasks, int) or not 1 <= max_tasks <= 10_000:
        raise ValueError("max_tasks must be an integer between 1 and 10000")
    if not math.isfinite(runtime_limit) or not 1 <= runtime_limit <= 86_400:
        raise ValueError("max_runtime_seconds must be finite and between 1 and 86400")

    deadline = time.monotonic() + runtime_limit

    def sleep_within_deadline(seconds: float) -> None:
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(seconds, remaining))

    completed = 0
    while (
        not stop_requested()
        and completed < max_tasks
        and time.monotonic() < deadline
    ):
        try:
            outcome = run_once(client, handlers)
        except ExternalAgentClientError:
            # A claim/heartbeat/result request may have reached the server even
            # when its response was lost. Stop instead of risking another claim.
            raise ExternalAgentClientError(
                "Runner stopped after an ambiguous API failure; task state may require reconciliation"
            ) from None
        if outcome == "idle":
            sleep_within_deadline(poll_seconds)
        else:
            completed += 1
            LOGGER.info("Task finished with status=%s (completed=%d)", outcome, completed)
    return completed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a bounded Research OS external agent")
    parser.add_argument("--once", action="store_true", help="claim at most one task and exit")
    parser.add_argument("--max-tasks", type=int, default=1, help="stop after N claimed tasks (1..10000)")
    parser.add_argument("--max-runtime-seconds", type=float, default=3600.0, help="mandatory wall-clock limit (1..86400)")
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    args = parser.parse_args(argv)

    base_url = os.environ.get("RESEARCH_OS_AGENT_BASE_URL", "").strip()
    try:
        token = _load_agent_token()
    except ValueError as exc:
        parser.error(str(exc))
    if not base_url or not token:
        parser.error("RESEARCH_OS_AGENT_BASE_URL and RESEARCH_OS_AGENT_TOKEN are required")

    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    client = ExternalAgentClient(base_url, token)
    identity = client.get_identity()
    LOGGER.info("Authenticated external agent id=%s", identity.get("id", "unknown"))
    stopping = False

    def request_stop(signum, frame):
        nonlocal stopping
        stopping = True
        LOGGER.info("Stop requested; no new tasks will be claimed")

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    if args.once:
        try:
            outcome = run_once(client, handlers=_configured_handlers())
            LOGGER.info("Single poll finished with status=%s", outcome)
            return 0
        except ExternalAgentClientError as exc:
            LOGGER.error("Single poll failed (error_type=%s)", type(exc).__name__)
            return 2

    try:
        run_loop(
            client,
            poll_seconds=args.poll_seconds,
            max_tasks=args.max_tasks,
            max_runtime_seconds=args.max_runtime_seconds,
            stop_requested=lambda: stopping,
            handlers=_configured_handlers(),
        )
    except KeyboardInterrupt:
        request_stop(signal.SIGINT, None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
