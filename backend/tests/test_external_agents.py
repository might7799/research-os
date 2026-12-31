import uuid

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.database import get_connection
from app import external_agents, external_agent_tasks
from app.external_agent_migrations import migrate_external_agent_schema
from app.main import app

client = TestClient(app)
migrate_external_agent_schema()


def register_user(prefix="external_agent"):
    suffix = uuid.uuid4().hex[:10]
    response = client.post(
        "/api/auth/register",
        json={
            "username": f"{prefix}_{suffix}",
            "email": f"{suffix}@example.com",
            "password": "StrongPass123!",
        },
    )
    assert response.status_code == 201
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id FROM users WHERE username = ?",
            (f"{prefix}_{suffix}",),
        ).fetchone()
    return {"Authorization": f"Bearer {response.json()['token']}"}, int(row["id"])


def create_payload(**overrides):
    payload = {
        "display_name": "Open Research Reviewer",
        "provider_kind": "local_open_source",
        "provider_name": "local-runtime",
        "model_name": "model-test",
        "agent_version": "0.1.0",
        "capabilities": ["research.literature_review", "research.methodology_review"],
    }
    payload.update(overrides)
    return payload


def enable_registry(monkeypatch, owner_id):
    monkeypatch.setenv("AGENT_NETWORK_SCHEMA_ENABLED", "1")
    monkeypatch.setenv("AGENT_NETWORK_OWNER_USER_ID", str(owner_id))
    monkeypatch.delenv("AGENT_NETWORK_ALLOW_HOSTED", raising=False)
    migrate_external_agent_schema()


def test_external_agent_token_is_opaque_scoped_and_shown_once(monkeypatch):
    headers, owner_id = register_user("external_owner")
    enable_registry(monkeypatch, owner_id)

    created = client.post(
        "/api/agent-network/v1/agents",
        headers=headers,
        json=create_payload(),
    )
    assert created.status_code == 201
    body = created.json()
    token = body["token"]
    agent = body["agent"]
    assert token.startswith("ros_ext_")
    assert len(token) > 40
    assert body["token_display"] == "shown_once"
    assert agent["status"] == "active"
    assert set(agent["scopes"]) == {"identity:read", "tasks:claim", "tasks:heartbeat", "tasks:submit"}
    assert "token_digest" not in agent
    assert "token" not in agent

    identity = client.get(
        "/api/agent-network/v1/agents/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert identity.status_code == 200
    assert identity.json()["id"] == agent["id"]
    assert identity.json()["capabilities"] == agent["capabilities"]

    listing = client.get("/api/agent-network/v1/agents", headers=headers)
    assert listing.status_code == 200
    assert listing.json()["agents"][0]["id"] == agent["id"]
    assert "token_digest" not in listing.text
    assert token not in listing.text

    with get_connection() as conn:
        stored = conn.execute(
            "SELECT token_digest FROM external_agents WHERE id = ?",
            (agent["id"],),
        ).fetchone()
        events = conn.execute(
            "SELECT metadata_json FROM external_agent_events WHERE external_agent_id = ?",
            (agent["id"],),
        ).fetchall()
    assert stored["token_digest"] != token
    assert len(stored["token_digest"]) == 64
    assert all(token not in row["metadata_json"] for row in events)

    audit = client.get(
        f"/api/agent-network/v1/agents/{agent['id']}/events",
        headers=headers,
    )
    assert audit.status_code == 200
    assert [event["event_type"] for event in audit.json()["events"]] == ["created_and_activated"]
    assert token not in audit.text


def test_concurrent_token_rotation_uses_compare_and_swap(monkeypatch):
    from contextlib import contextmanager

    monkeypatch.setenv("AGENT_NETWORK_SCHEMA_ENABLED", "1")
    calls = []

    class FakeCursor:
        rowcount = 0

        def fetchone(self):
            return {"status": "active", "token_digest": "previous-digest"}

    class FakeConnection:
        def execute(self, query, params):
            calls.append((query, params))
            if query.startswith("SELECT status, token_digest"):
                return FakeCursor()
            if query.startswith("UPDATE external_agents SET token_digest"):
                return FakeCursor()
            raise AssertionError(f"Unexpected query in rotation CAS test: {query}")

    @contextmanager
    def fake_connection():
        yield FakeConnection()

    monkeypatch.setattr(external_agents, "get_connection", fake_connection)
    with pytest.raises(HTTPException) as error:
        external_agents.rotate_agent_token(1, 1, "agent-cas-race")

    assert error.value.status_code == 409
    update_query, update_params = calls[1]
    assert "AND token_digest = ?" in update_query
    assert update_params[-1] == "previous-digest"


def test_task_mutation_rechecks_identity_expiry_inside_transaction(monkeypatch):
    headers, owner_id = register_user("external_identity_expiry_race")
    enable_registry(monkeypatch, owner_id)
    created = client.post(
        "/api/agent-network/v1/agents", headers=headers, json=create_payload()
    ).json()
    agent = external_agents.authenticate_external_agent(
        f"Bearer {created['token']}", required_scope="tasks:claim"
    )

    with get_connection() as conn:
        conn.execute(
            "UPDATE external_agents SET expires_at = '2000-01-01 00:00:00' WHERE id = ?",
            (created["agent"]["id"],),
        )
        with pytest.raises(HTTPException) as error:
            external_agent_tasks._lock_active_credential(conn, agent)
    assert error.value.status_code == 401


def test_external_agent_rotation_invalidates_previous_token(monkeypatch):
    headers, owner_id = register_user("external_rotate")
    enable_registry(monkeypatch, owner_id)
    created = client.post(
        "/api/agent-network/v1/agents", headers=headers, json=create_payload()
    ).json()
    old_token = created["token"]

    rotated = client.post(
        f"/api/agent-network/v1/agents/{created['agent']['id']}/rotate-token",
        headers=headers,
    )
    assert rotated.status_code == 200
    new_token = rotated.json()["token"]
    assert new_token != old_token
    assert client.get(
        "/api/agent-network/v1/agents/me",
        headers={"Authorization": f"Bearer {old_token}"},
    ).status_code == 401
    assert client.get(
        "/api/agent-network/v1/agents/me",
        headers={"Authorization": f"Bearer {new_token}"},
    ).status_code == 200


def test_external_agent_suspend_activate_and_revoke_lifecycle(monkeypatch):
    headers, owner_id = register_user("external_lifecycle")
    enable_registry(monkeypatch, owner_id)
    created = client.post(
        "/api/agent-network/v1/agents", headers=headers, json=create_payload()
    ).json()
    token = created["token"]
    agent_id = created["agent"]["id"]
    auth_headers = {"Authorization": f"Bearer {token}"}

    suspended = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/suspend", headers=headers
    )
    assert suspended.status_code == 200
    assert suspended.json()["status"] == "suspended"
    assert client.get("/api/agent-network/v1/agents/me", headers=auth_headers).status_code == 401

    activated = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/activate", headers=headers
    )
    assert activated.status_code == 200
    assert client.get("/api/agent-network/v1/agents/me", headers=auth_headers).status_code == 200

    revoked = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/revoke", headers=headers
    )
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"
    assert client.get("/api/agent-network/v1/agents/me", headers=auth_headers).status_code == 401
    assert client.post(
        f"/api/agent-network/v1/agents/{agent_id}/activate", headers=headers
    ).status_code == 409


def test_external_agent_registry_is_owner_only_and_hosted_is_opt_in(monkeypatch):
    owner_headers, owner_id = register_user("external_owner_only")
    other_headers, _ = register_user("external_non_owner")
    enable_registry(monkeypatch, owner_id)

    denied = client.post(
        "/api/agent-network/v1/agents",
        headers=other_headers,
        json=create_payload(),
    )
    assert denied.status_code == 403

    hosted = client.post(
        "/api/agent-network/v1/agents",
        headers=owner_headers,
        json=create_payload(provider_kind="hosted"),
    )
    assert hosted.status_code == 403

    invalid_capability = client.post(
        "/api/agent-network/v1/agents",
        headers=owner_headers,
        json=create_payload(capabilities=["admin:all"]),
    )
    assert invalid_capability.status_code == 422


def test_external_agent_registry_fails_closed_when_disabled(monkeypatch):
    headers, owner_id = register_user("external_disabled")
    monkeypatch.setenv("AGENT_NETWORK_OWNER_USER_ID", str(owner_id))
    monkeypatch.setenv("AGENT_NETWORK_SCHEMA_ENABLED", "0")
    response = client.get("/api/agent-network/v1/agents", headers=headers)
    assert response.status_code == 503


def test_external_agent_expired_token_and_invalid_authorization_are_rejected(monkeypatch):
    headers, owner_id = register_user("external_expiry")
    enable_registry(monkeypatch, owner_id)
    created = client.post(
        "/api/agent-network/v1/agents", headers=headers, json=create_payload()
    ).json()
    token = created["token"]
    auth_headers = {"Authorization": f"Bearer {token}"}

    assert client.get("/api/agent-network/v1/agents/me").status_code == 401
    assert client.get(
        "/api/agent-network/v1/agents/me",
        headers={"Authorization": "Basic invalid"},
    ).status_code == 401
    assert client.get(
        "/api/agent-network/v1/agents/me",
        headers={"Authorization": "Bearer ros_ext_invalid"},
    ).status_code == 401

    with get_connection() as conn:
        conn.execute(
            "UPDATE external_agents SET expires_at = '2000-01-01 00:00:00' WHERE id = ?",
            (created["agent"]["id"],),
        )
    assert client.get("/api/agent-network/v1/agents/me", headers=auth_headers).status_code == 401


def test_external_agent_cannot_request_privileged_scopes(monkeypatch):
    headers, owner_id = register_user("external_scopes")
    enable_registry(monkeypatch, owner_id)
    response = client.post(
        "/api/agent-network/v1/agents",
        headers=headers,
        json=create_payload(scopes=["tasks:claim", "admin:all"]),
    )
    assert response.status_code == 422


def test_external_agent_rejects_blank_identity_metadata(monkeypatch):
    headers, owner_id = register_user("external_blank")
    enable_registry(monkeypatch, owner_id)
    response = client.post(
        "/api/agent-network/v1/agents",
        headers=headers,
        json=create_payload(display_name="   "),
    )
    assert response.status_code == 422


def test_external_agent_token_lifetime_is_server_bounded(monkeypatch):
    monkeypatch.delenv("AGENT_NETWORK_TOKEN_TTL_DAYS", raising=False)
    assert external_agents._token_ttl_days() == 30
    monkeypatch.setenv("AGENT_NETWORK_TOKEN_TTL_DAYS", "7")
    assert external_agents._token_ttl_days() == 7
    monkeypatch.setenv("AGENT_NETWORK_TOKEN_TTL_DAYS", "90")
    assert external_agents._token_ttl_days() == 30
    monkeypatch.setenv("AGENT_NETWORK_TOKEN_TTL_DAYS", "invalid")
    assert external_agents._token_ttl_days() == 30


def test_external_agent_task_full_pull_heartbeat_and_result_cycle(monkeypatch):
    headers, owner_id = register_user("external_task_cycle")
    enable_registry(monkeypatch, owner_id)
    created = client.post(
        "/api/agent-network/v1/agents",
        headers=headers,
        json=create_payload(),
    ).json()
    agent_id = created["agent"]["id"]
    agent_headers = {"Authorization": f"Bearer {created['token']}"}

    task_response = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/tasks",
        headers=headers,
        json={
            "task_type": "general_research",
            "objective": "Review the supplied research question and identify evidence gaps.",
            "context": {"research_question": "Does spaced learning reduce cognitive load?"},
            "idempotency_key": "task-cycle-001",
        },
    )
    assert task_response.status_code == 201
    task = task_response.json()
    assert task["status"] == "queued"

    duplicate = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/tasks",
        headers=headers,
        json={
            "task_type": "general_research",
            "objective": "Review the supplied research question and identify evidence gaps.",
            "context": {"research_question": "Does spaced learning reduce cognitive load?"},
            "idempotency_key": "task-cycle-001",
        },
    )
    assert duplicate.status_code == 201
    assert duplicate.json()["id"] == task["id"]

    conflict = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/tasks",
        headers=headers,
        json={
            "task_type": "general_research",
            "objective": "Different task under the same idempotency key",
            "context": {},
            "idempotency_key": "task-cycle-001",
        },
    )
    assert conflict.status_code == 409

    claimed = client.post("/api/agent-network/v1/tasks/claim", headers=agent_headers)
    assert claimed.status_code == 200
    claimed_task = claimed.json()["task"]
    assert claimed_task["id"] == task["id"]
    assert claimed_task["status"] == "running"
    assert claimed_task["context"]["research_question"].startswith("Does spaced")

    heartbeat = client.post(
        f"/api/agent-network/v1/tasks/{task['id']}/heartbeat",
        headers=agent_headers,
        json={"lease_seconds": 90},
    )
    assert heartbeat.status_code == 200

    submitted = client.post(
        f"/api/agent-network/v1/tasks/{task['id']}/result",
        headers=agent_headers,
        json={
            "status": "succeeded",
            "result": {
                "summary": "The task was completed.",
                "limitations": ["No external source retrieval was performed."],
            },
        },
    )
    assert submitted.status_code == 200
    assert submitted.json()["status"] == "succeeded"

    final_task = client.get(
        f"/api/agent-network/v1/tasks/{task['id']}", headers=headers
    )
    assert final_task.status_code == 200
    assert final_task.json()["status"] == "succeeded"
    assert final_task.json()["result"]["summary"] == "The task was completed."

    events = client.get(
        f"/api/agent-network/v1/tasks/{task['id']}/events", headers=headers
    )
    assert events.status_code == 200
    assert [event["event_type"] for event in events.json()["events"]] == [
        "created", "claimed", "heartbeat", "succeeded"
    ]


def test_external_agent_tasks_are_scoped_to_identity_and_capability(monkeypatch):
    headers, owner_id = register_user("external_task_scope")
    enable_registry(monkeypatch, owner_id)
    first = client.post(
        "/api/agent-network/v1/agents", headers=headers, json=create_payload()
    ).json()
    second = client.post(
        "/api/agent-network/v1/agents",
        headers=headers,
        json=create_payload(
            display_name="Methodology Only",
            capabilities=["research.methodology_review"],
        ),
    ).json()
    first_headers = {"Authorization": f"Bearer {first['token']}"}
    second_headers = {"Authorization": f"Bearer {second['token']}"}

    denied = client.post(
        f"/api/agent-network/v1/agents/{second['agent']['id']}/tasks",
        headers=headers,
        json={"task_type": "general_research", "objective": "Not allowed"},
    )
    assert denied.status_code == 403

    task = client.post(
        f"/api/agent-network/v1/agents/{first['agent']['id']}/tasks",
        headers=headers,
        json={"task_type": "general_research", "objective": "Assigned only to first identity"},
    ).json()
    assert client.post(
        "/api/agent-network/v1/tasks/claim", headers=second_headers
    ).json()["task"] is None
    claimed = client.post(
        "/api/agent-network/v1/tasks/claim", headers=first_headers
    ).json()["task"]
    assert claimed["id"] == task["id"]

    wrong_agent_result = client.post(
        f"/api/agent-network/v1/tasks/{task['id']}/result",
        headers=second_headers,
        json={"status": "succeeded", "result": {"text": "forged"}},
    )
    assert wrong_agent_result.status_code == 409


def test_external_agent_task_rejects_oversized_context_and_result(monkeypatch):
    headers, owner_id = register_user("external_task_limits")
    enable_registry(monkeypatch, owner_id)
    created = client.post(
        "/api/agent-network/v1/agents", headers=headers, json=create_payload()
    ).json()
    agent_id = created["agent"]["id"]
    agent_headers = {"Authorization": f"Bearer {created['token']}"}

    oversized = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/tasks",
        headers=headers,
        json={
            "task_type": "general_research",
            "objective": "Check size enforcement",
            "context": {"large": "x" * 13000},
        },
    )
    assert oversized.status_code == 422

    task = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/tasks",
        headers=headers,
        json={"task_type": "general_research", "objective": "Result size test"},
    ).json()
    claimed = client.post("/api/agent-network/v1/tasks/claim", headers=agent_headers)
    assert claimed.json()["task"]["id"] == task["id"]
    too_large = client.post(
        f"/api/agent-network/v1/tasks/{task['id']}/result",
        headers=agent_headers,
        json={"status": "succeeded", "result": {"large": "x" * 25000}},
    )
    assert too_large.status_code == 422


def test_external_agent_task_cannot_submit_after_lease_expiry(monkeypatch):
    headers, owner_id = register_user("external_task_expired")
    enable_registry(monkeypatch, owner_id)
    created = client.post(
        "/api/agent-network/v1/agents", headers=headers, json=create_payload()
    ).json()
    agent_id = created["agent"]["id"]
    agent_headers = {"Authorization": f"Bearer {created['token']}"}
    task = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/tasks",
        headers=headers,
        json={"task_type": "general_research", "objective": "Lease expiry test"},
    ).json()
    client.post("/api/agent-network/v1/tasks/claim", headers=agent_headers)

    with get_connection() as conn:
        conn.execute(
            "UPDATE external_agent_tasks SET lease_expires_at = '2000-01-01 00:00:00' WHERE id = ?",
            (task["id"],),
        )
    response = client.post(
        f"/api/agent-network/v1/tasks/{task['id']}/result",
        headers=agent_headers,
        json={"status": "succeeded", "result": {"text": "stale result"}},
    )
    assert response.status_code == 409


def test_external_agent_task_lease_expiry_allows_bounded_reclaim(monkeypatch):
    headers, owner_id = register_user("external_task_reclaim")
    enable_registry(monkeypatch, owner_id)
    created = client.post(
        "/api/agent-network/v1/agents", headers=headers, json=create_payload()
    ).json()
    agent_id = created["agent"]["id"]
    agent_headers = {"Authorization": f"Bearer {created['token']}"}
    task = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/tasks",
        headers=headers,
        json={"task_type": "general_research", "objective": "Reclaim expired work"},
    ).json()

    first = client.post("/api/agent-network/v1/tasks/claim", headers=agent_headers).json()["task"]
    assert first["attempt_count"] == 1
    with get_connection() as conn:
        conn.execute(
            "UPDATE external_agent_tasks SET lease_expires_at = '2000-01-01 00:00:00' WHERE id = ?",
            (task["id"],),
        )

    second = client.post("/api/agent-network/v1/tasks/claim", headers=agent_headers).json()["task"]
    assert second["id"] == task["id"]
    assert second["attempt_count"] == 2

    with get_connection() as conn:
        conn.execute(
            "UPDATE external_agent_tasks SET lease_expires_at = '2000-01-01 00:00:00', attempt_count = 3 WHERE id = ?",
            (task["id"],),
        )
    assert client.post("/api/agent-network/v1/tasks/claim", headers=agent_headers).json()["task"] is None
    final_task = client.get(f"/api/agent-network/v1/tasks/{task['id']}", headers=headers).json()
    assert final_task["status"] == "failed"
    assert final_task["error_code"] == "lease_expired_max_attempts"


def test_external_identity_without_research_capability_cannot_claim_tasks(monkeypatch):
    headers, owner_id = register_user("external_task_no_scope")
    enable_registry(monkeypatch, owner_id)
    created = client.post(
        "/api/agent-network/v1/agents",
        headers=headers,
        json=create_payload(capabilities=["engineering.code_review"]),
    ).json()
    auth_headers = {"Authorization": f"Bearer {created['token']}"}
    assert created["agent"]["scopes"] == ["identity:read"]
    denied = client.post("/api/agent-network/v1/tasks/claim", headers=auth_headers)
    assert denied.status_code == 403


def test_external_agent_task_owner_can_cancel_and_prevent_late_result(monkeypatch):
    headers, owner_id = register_user("external_task_cancel")
    enable_registry(monkeypatch, owner_id)
    created = client.post(
        "/api/agent-network/v1/agents", headers=headers, json=create_payload()
    ).json()
    agent_id = created["agent"]["id"]
    agent_headers = {"Authorization": f"Bearer {created['token']}"}
    task = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/tasks",
        headers=headers,
        json={"task_type": "general_research", "objective": "Owner cancellation test"},
    ).json()
    client.post("/api/agent-network/v1/tasks/claim", headers=agent_headers)

    cancelled = client.post(
        f"/api/agent-network/v1/tasks/{task['id']}/cancel", headers=headers
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    late_result = client.post(
        f"/api/agent-network/v1/tasks/{task['id']}/result",
        headers=agent_headers,
        json={"status": "succeeded", "result": {"text": "too late"}},
    )
    assert late_result.status_code == 409


def test_external_agent_can_claim_a_specific_queued_task(monkeypatch):
    headers, owner_id = register_user("external_targeted_claim")
    enable_registry(monkeypatch, owner_id)
    created = client.post(
        "/api/agent-network/v1/agents", headers=headers, json=create_payload()
    ).json()
    agent_id = created["agent"]["id"]
    agent_headers = {"Authorization": f"Bearer {created['token']}"}

    older = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/tasks",
        headers=headers,
        json={"task_type": "general_research", "objective": "Older unrelated task"},
    ).json()
    target = client.post(
        f"/api/agent-network/v1/agents/{agent_id}/tasks",
        headers=headers,
        json={"task_type": "research_design", "objective": "Exact requested task"},
    ).json()

    claimed = client.post(
        "/api/agent-network/v1/tasks/claim",
        headers=agent_headers,
        json={"task_id": target["id"]},
    )
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["task"]["id"] == target["id"]

    older_state = client.get(
        f"/api/agent-network/v1/tasks/{older['id']}", headers=headers
    )
    assert older_state.status_code == 200
    assert older_state.json()["status"] == "queued"

    missing = client.post(
        "/api/agent-network/v1/tasks/claim",
        headers=agent_headers,
        json={"task_id": str(uuid.uuid4())},
    )
    assert missing.status_code == 200
    assert missing.json()["task"] is None

    malformed = client.post(
        "/api/agent-network/v1/tasks/claim",
        headers=agent_headers,
        json={"task_id": " "},
    )
    assert malformed.status_code == 422
