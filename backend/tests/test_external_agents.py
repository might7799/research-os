import uuid

from fastapi.testclient import TestClient

from app.database import get_connection
from app import external_agents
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
    assert agent["scopes"] == ["identity:read"]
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
