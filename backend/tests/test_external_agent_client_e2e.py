"""Network-level acceptance tests for the reference external-agent client.

The end-to-end test starts the actual FastAPI app on a loopback TCP port and
uses urllib over HTTP; it is not an in-process TestClient transport test.
"""
import json
import os
import socket
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
import uvicorn

from app.database import get_connection
from app.external_agent_client import ExternalAgentClient, ExternalAgentClientError
from app.external_agent_migrations import migrate_external_agent_schema
from app.main import app


def _wait_for_server(server, thread):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if server.started and server.servers:
            sockets = server.servers[0].sockets
            if sockets:
                return sockets[0].getsockname()[1]
        if not thread.is_alive():
            break
        time.sleep(0.025)
    raise RuntimeError("Uvicorn did not become ready on the loopback test socket")


def test_reference_client_completes_real_http_task_cycle(monkeypatch):
    monkeypatch.setenv("AGENT_NETWORK_SCHEMA_ENABLED", "1")
    monkeypatch.setenv("AGENT_NETWORK_ALLOW_HOSTED", "0")
    monkeypatch.setenv("RESEARCH_OS_RATE_LIMIT_ENABLED", "0")
    migrate_external_agent_schema()

    suffix = uuid.uuid4().hex[:12]
    username = f"agent_http_{suffix}"
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]

    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="critical",
        access_log=False, lifespan="off",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        actual_port = _wait_for_server(server, thread)
        base_url = f"http://127.0.0.1:{actual_port}"

        with httpx.Client(base_url=base_url, timeout=5.0) as owner:
            registered = owner.post(
                "/api/auth/register",
                json={
                    "username": username,
                    "email": f"{suffix}@example.com",
                    "password": "StrongPass123!",
                },
            )
            assert registered.status_code == 201, registered.text
            owner_token = registered.json()["token"]
            with get_connection() as conn:
                owner_row = conn.execute(
                    "SELECT id FROM users WHERE username = ?", (username,)
                ).fetchone()
            assert owner_row is not None
            monkeypatch.setenv("AGENT_NETWORK_OWNER_USER_ID", str(owner_row["id"]))

            created = owner.post(
                "/api/agent-network/v1/agents",
                headers={"Authorization": f"Bearer {owner_token}"},
                json={
                    "display_name": "Loopback Reference Agent",
                    "provider_kind": "local_open_source",
                    "provider_name": "deterministic-e2e",
                    "model_name": "none",
                    "agent_version": "0.1.0",
                    "capabilities": ["research.literature_review"],
                },
            )
            assert created.status_code == 201, created.text
            identity_payload = created.json()
            bearer = identity_payload["token"]
            agent_id = identity_payload["agent"]["id"]

            created_second = owner.post(
                "/api/agent-network/v1/agents",
                headers={"Authorization": f"Bearer {owner_token}"},
                json={
                    "display_name": "Loopback Reference Agent Two",
                    "provider_kind": "local_open_source",
                    "provider_name": "deterministic-e2e",
                    "model_name": "none",
                    "agent_version": "0.1.0",
                    "capabilities": ["research.literature_review"],
                },
            )
            assert created_second.status_code == 201, created_second.text
            second_bearer = created_second.json()["token"]
            second_agent_id = created_second.json()["agent"]["id"]
            assert second_agent_id != agent_id

            queued = owner.post(
                f"/api/agent-network/v1/agents/{agent_id}/tasks",
                headers={"Authorization": f"Bearer {owner_token}"},
                json={
                    "task_type": "general_research",
                    "objective": "Return a deterministic connectivity diagnostic.",
                    "context": {"fixture": "loopback-http", "expected": "reachable"},
                    "idempotency_key": f"http-e2e-{suffix}",
                },
            )
            assert queued.status_code == 201, queued.text
            task_id = queued.json()["id"]
            assert queued.json()["status"] == "queued"

            second_queued = owner.post(
                f"/api/agent-network/v1/agents/{second_agent_id}/tasks",
                headers={"Authorization": f"Bearer {owner_token}"},
                json={
                    "task_type": "general_research",
                    "objective": "Second identity isolation fixture.",
                    "context": {"fixture": "second-agent", "expected": "isolated"},
                    "idempotency_key": f"http-e2e-second-{suffix}",
                },
            )
            assert second_queued.status_code == 201, second_queued.text
            second_task_id = second_queued.json()["id"]

        agent = ExternalAgentClient(base_url, bearer, timeout=5)
        assert bearer not in repr(agent)
        identity = agent.get_identity()
        assert identity["id"] == agent_id
        assert "tasks:claim" in identity["scopes"]

        # Launch the runner as a separate OS process. It must authenticate,
        # claim, heartbeat, handle, and submit over the live loopback socket.
        runner_env = os.environ.copy()
        runner_env["RESEARCH_OS_AGENT_BASE_URL"] = base_url
        runner_env["RESEARCH_OS_AGENT_TOKEN"] = bearer
        # Explicitly enable the receipt-only fixture; it is not a research handler.
        runner_env["RESEARCH_OS_ENABLE_RECEIPT_HANDLER"] = "1"
        runner_env["PYTHONPATH"] = os.pathsep.join(
            item for item in ("backend", runner_env.get("PYTHONPATH", "")) if item
        )
        second_env = runner_env.copy()
        second_env["RESEARCH_OS_AGENT_TOKEN"] = second_bearer
        command = [sys.executable, "-m", "app.external_agent_runner", "--once"]
        # Start both independent identities concurrently to exercise isolation
        # under overlapping HTTP requests, not just sequential happy paths.
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_future = pool.submit(
                subprocess.run, command, env=runner_env, capture_output=True,
                text=True, timeout=15, check=False,
            )
            second_future = pool.submit(
                subprocess.run, command, env=second_env, capture_output=True,
                text=True, timeout=15, check=False,
            )
            first_process = first_future.result(timeout=20)
            second_process = second_future.result(timeout=20)
        assert first_process.returncode == 0, first_process.stderr
        assert bearer not in first_process.stdout + first_process.stderr
        assert second_process.returncode == 0, second_process.stderr
        assert second_bearer not in second_process.stdout + second_process.stderr

        with httpx.Client(base_url=base_url, timeout=5.0) as owner:
            headers = {"Authorization": f"Bearer {owner_token}"}
            final_task = owner.get(f"/api/agent-network/v1/tasks/{task_id}", headers=headers)
            assert final_task.status_code == 200
            assert final_task.json()["status"] == "succeeded"
            assert final_task.json()["result"]["provider_calls"] == 0
            assert final_task.json()["result"]["mode"] == "deterministic_intake_only"
            assert final_task.json()["result"]["scientific_assessment"] == "not_performed"

            second_final = owner.get(
                f"/api/agent-network/v1/tasks/{second_task_id}", headers=headers
            )
            assert second_final.status_code == 200
            assert second_final.json()["status"] == "succeeded"
            assert second_final.json()["external_agent_id"] == second_agent_id

            events = owner.get(
                f"/api/agent-network/v1/tasks/{task_id}/events", headers=headers
            )
            assert events.status_code == 200
            event_types = [event["event_type"] for event in events.json()["events"]]
            assert event_types == ["created", "claimed", "heartbeat", "succeeded"]

        # Simulate an abrupt OS-process crash immediately after a successful
        # claim. The owner expires the abandoned lease in the disposable test
        # database; a fresh runner process must reclaim and finish the task.
        with httpx.Client(base_url=base_url, timeout=5.0) as owner:
            crash_queued = owner.post(
                f"/api/agent-network/v1/agents/{agent_id}/tasks",
                headers={"Authorization": f"Bearer {owner_token}"},
                json={
                    "task_type": "general_research",
                    "objective": "Verify recovery after an external runner process crash.",
                    "context": {"fixture": "crash-reclaim"},
                    "idempotency_key": f"http-e2e-crash-{suffix}",
                },
            )
            assert crash_queued.status_code == 201, crash_queued.text
            crash_task_id = crash_queued.json()["id"]
        crash_script = (
            "import os; "
            "from app.external_agent_client import ExternalAgentClient; "
            "client = ExternalAgentClient(os.environ['RESEARCH_OS_AGENT_BASE_URL'], "
            "os.environ['RESEARCH_OS_AGENT_TOKEN']); "
            "task = client.claim_task(); "
            "print(task['id'] if task else 'NO_TASK', flush=True); "
            "os._exit(73)"
        )
        crashed = subprocess.run(
            [sys.executable, "-c", crash_script],
            env=runner_env, capture_output=True, text=True, timeout=10, check=False,
        )
        assert crashed.returncode == 73
        assert crashed.stdout.strip() == crash_task_id

        with get_connection() as conn:
            conn.execute(
                "UPDATE external_agent_tasks SET lease_expires_at = '2000-01-01 00:00:00' WHERE id = ?",
                (crash_task_id,),
            )

        recovered = subprocess.run(
            command, env=runner_env, capture_output=True, text=True,
            timeout=15, check=False,
        )
        assert recovered.returncode == 0, recovered.stderr
        assert bearer not in recovered.stdout + recovered.stderr

        with httpx.Client(base_url=base_url, timeout=5.0) as owner:
            headers = {"Authorization": f"Bearer {owner_token}"}
            recovered_task = owner.get(
                f"/api/agent-network/v1/tasks/{crash_task_id}", headers=headers
            )
            assert recovered_task.status_code == 200
            assert recovered_task.json()["status"] == "succeeded"
            assert recovered_task.json()["attempt_count"] == 2
            recovered_events = owner.get(
                f"/api/agent-network/v1/tasks/{crash_task_id}/events", headers=headers
            )
            assert recovered_events.status_code == 200
            assert [event["event_type"] for event in recovered_events.json()["events"]] == [
                "created", "claimed", "claimed", "heartbeat", "succeeded"
            ]

        invalid_agent = ExternalAgentClient(base_url, "ros_ext_" + "a" * 43, timeout=5)
        with pytest.raises(ExternalAgentClientError) as error:
            invalid_agent.get_identity()
        assert error.value.status_code == 401
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        assert not thread.is_alive(), "Uvicorn loopback test server did not stop cleanly"


def test_client_rejects_non_loopback_http_and_malformed_tokens():
    with pytest.raises(ValueError):
        ExternalAgentClient("http://example.com", "ros_ext_" + "a" * 43)
    with pytest.raises(ValueError):
        ExternalAgentClient("https://example.com", "ros_ext_bad\\r\\nAuthorization: forged")


def test_client_never_follows_redirects_with_bearer_credentials():
    captured_redirect_target = []

    class RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/capture":
                captured_redirect_target.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"captured": true}')
                return
            self.send_response(302)
            self.send_header("Location", "/capture")
            self.end_headers()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = ExternalAgentClient(
            f"http://127.0.0.1:{server.server_port}",
            "ros_ext_" + "a" * 43,
            timeout=5,
        )
        with pytest.raises(ExternalAgentClientError) as error:
            client.get_identity()
        assert error.value.status_code == 302
        assert captured_redirect_target == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


def test_client_does_not_reflect_remote_error_body_into_exception():
    leaked_value = "ros_ext_" + "b" * 43

    class ErrorHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"detail": f"invalid credential {leaked_value}\\nforged log line"}).encode()
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), ErrorHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = ExternalAgentClient(
            f"http://127.0.0.1:{server.server_port}",
            "ros_ext_" + "a" * 43,
            timeout=5,
        )
        with pytest.raises(ExternalAgentClientError) as error:
            client.get_identity()
        assert error.value.status_code == 401
        assert str(error.value) == "API request failed"
        assert leaked_value not in str(error.value)
        assert "forged log line" not in str(error.value)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()
