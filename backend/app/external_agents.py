"""Owner-managed external agent identities and bearer authentication.

External task execution is implemented in external_agent_tasks.py and uses
separate server-controlled task scopes.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.database import get_connection

TOKEN_PREFIX = "ros_ext_"
TOKEN_BYTES = 32
TOKEN_TTL_DAYS = 30


def _token_ttl_days() -> int:
    raw = os.getenv("AGENT_NETWORK_TOKEN_TTL_DAYS", str(TOKEN_TTL_DAYS)).strip()
    try:
        configured = int(raw)
    except ValueError:
        return TOKEN_TTL_DAYS
    return max(1, min(TOKEN_TTL_DAYS, configured))


GRANTED_SCOPES = frozenset({"identity:read"})
TASK_CAPABILITIES = frozenset({
    "research.literature_review",
    "research.methodology_review",
    "research.evidence_audit",
})
TASK_SCOPES = frozenset({"tasks:claim", "tasks:heartbeat", "tasks:submit"})
ALLOWED_CAPABILITIES = frozenset({
    "research.literature_review",
    "research.methodology_review",
    "research.evidence_audit",
    "engineering.code_review",
    "engineering.test_design",
    "security.threat_review",
})


class ExternalAgentCreate(BaseModel):
    display_name: str = Field(min_length=2, max_length=100)
    provider_kind: Literal["local_open_source", "hosted"]
    provider_name: str = Field(min_length=2, max_length=100)
    model_name: str | None = Field(default=None, max_length=120)
    agent_version: str = Field(min_length=1, max_length=40)
    capabilities: list[str] = Field(default_factory=list, max_length=8)

    model_config = ConfigDict(extra="forbid")


def _enabled() -> bool:
    return (
        os.getenv("AGENT_NETWORK_SCHEMA_ENABLED", "0").strip().lower()
        in {"1", "true", "yes"}
    )


def _owner_id() -> int | None:
    raw = os.getenv("AGENT_NETWORK_OWNER_USER_ID", "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        return None
    return int(raw)


def _require_enabled() -> None:
    if not _enabled():
        raise HTTPException(status_code=503, detail="External agent registry is disabled")


def _require_owner(user: dict) -> int:
    _require_enabled()
    owner_id = _owner_id()
    if owner_id is None:
        raise HTTPException(status_code=503, detail="External agent owner is not configured")
    if int(user.get("id", 0)) != owner_id:
        raise HTTPException(status_code=403, detail="Owner permission required")
    return owner_id


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _public_agent(row: Any) -> dict:
    item = dict(row)
    item["capabilities"] = json.loads(item.pop("capabilities_json") or "[]")
    item["scopes"] = json.loads(item.pop("scopes_json") or "[]")
    item.pop("token_digest", None)
    return item


def _event(conn, agent_id: str, owner_id: int, actor_id: int,
           event_type: str, metadata: dict | None = None) -> None:
    conn.execute(
        """INSERT INTO external_agent_events
           (external_agent_id, owner_user_id, actor_user_id, event_type, metadata_json)
           VALUES (?, ?, ?, ?, ?)""",
        (agent_id, owner_id, actor_id, event_type, _json(metadata or {})),
    )


def create_agent(
    owner_id: int, actor_id: int, payload: ExternalAgentCreate
) -> tuple[dict, str]:
    _require_enabled()
    if not all((payload.display_name.strip(), payload.provider_name.strip(), payload.agent_version.strip())):
        raise HTTPException(
            status_code=422,
            detail="Display name, provider name, and agent version must not be blank",
        )
    hosted_enabled = os.getenv("AGENT_NETWORK_ALLOW_HOSTED", "0").lower() in {
        "1", "true", "yes"
    }
    if payload.provider_kind == "hosted" and not hosted_enabled:
        raise HTTPException(status_code=403, detail="Hosted agents are not enabled")
    unknown = sorted(set(payload.capabilities) - ALLOWED_CAPABILITIES)
    if unknown:
        raise HTTPException(status_code=422, detail="Unsupported capability")
    if len(set(payload.capabilities)) != len(payload.capabilities):
        raise HTTPException(status_code=422, detail="Duplicate capabilities are not allowed")
    granted_scopes = set(GRANTED_SCOPES)
    if set(payload.capabilities) & TASK_CAPABILITIES:
        granted_scopes.update(TASK_SCOPES)

    agent_id = str(uuid.uuid4())
    token = TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)
    now = _utc_now()
    expires = now + timedelta(days=_token_ttl_days())
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO external_agents
               (id, owner_user_id, display_name, provider_kind, provider_name,
                model_name, agent_version, capabilities_json, scopes_json, status,
                token_digest, token_prefix, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)""",
            (
                agent_id, owner_id, payload.display_name.strip(), payload.provider_kind,
                payload.provider_name.strip(), (payload.model_name or "").strip() or None,
                payload.agent_version.strip(), _json(payload.capabilities),
                _json(sorted(granted_scopes)), _token_digest(token), token[:16],
                now, expires,
            ),
        )
        _event(conn, agent_id, owner_id, actor_id, "created_and_activated", {
            "provider_kind": payload.provider_kind,
            "capabilities": sorted(payload.capabilities),
            "granted_scopes": sorted(granted_scopes),
        })
        row = conn.execute(
            """SELECT id, owner_user_id, display_name, provider_kind, provider_name,
                      model_name, agent_version, capabilities_json, scopes_json, status,
                      token_prefix, created_at, expires_at, last_used_at, revoked_at
               FROM external_agents WHERE id = ? AND owner_user_id = ?""",
            (agent_id, owner_id),
        ).fetchone()
    return _public_agent(row), token


def list_agents(owner_id: int) -> list[dict]:
    _require_enabled()
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT id, owner_user_id, display_name, provider_kind, provider_name,
                      model_name, agent_version, capabilities_json, scopes_json, status,
                      token_prefix, created_at, expires_at, last_used_at, revoked_at
               FROM external_agents WHERE owner_user_id = ? ORDER BY created_at DESC""",
            (owner_id,),
        ).fetchall()
    return [_public_agent(row) for row in rows]


def list_agent_events(owner_id: int, agent_id: str) -> list[dict]:
    _require_enabled()
    with get_connection() as conn:
        owned = conn.execute(
            "SELECT id FROM external_agents WHERE id = ? AND owner_user_id = ?",
            (agent_id, owner_id),
        ).fetchone()
        if not owned:
            raise HTTPException(status_code=404, detail="External agent not found")
        rows = conn.execute(
            """SELECT actor_user_id, event_type, metadata_json, created_at
               FROM external_agent_events
               WHERE external_agent_id = ? AND owner_user_id = ?
               ORDER BY id ASC""",
            (agent_id, owner_id),
        ).fetchall()
    return [
        {
            "actor_user_id": row["actor_user_id"],
            "event_type": row["event_type"],
            "metadata": json.loads(row["metadata_json"] or "{}"),
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def change_agent_status(
    owner_id: int, actor_id: int, agent_id: str, action: str
) -> dict:
    _require_enabled()
    allowed = {"suspend": "suspended", "activate": "active", "revoke": "revoked"}
    if action not in allowed:
        raise ValueError("Unsupported lifecycle action")
    new_status = allowed[action]
    with get_connection() as conn:
        row = conn.execute(
            "SELECT status, expires_at FROM external_agents WHERE id = ? AND owner_user_id = ?",
            (agent_id, owner_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="External agent not found")
        if row["status"] == "revoked":
            raise HTTPException(status_code=409, detail="Revoked identities cannot be reactivated")
        if action == "activate" and str(row["expires_at"]) <= _utc_now().strftime("%Y-%m-%d %H:%M:%S"):
            raise HTTPException(status_code=409, detail="Expired identity must receive a new token")
        if action == "revoke":
            cursor = conn.execute(
                """UPDATE external_agents SET status = 'revoked', token_digest = NULL,
                   revoked_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND owner_user_id = ? AND status = ?""",
                (agent_id, owner_id, row["status"]),
            )
        else:
            cursor = conn.execute(
                """UPDATE external_agents SET status = ?
                   WHERE id = ? AND owner_user_id = ? AND status = ?""",
                (new_status, agent_id, owner_id, row["status"]),
            )
        if cursor.rowcount != 1:
            raise HTTPException(status_code=409, detail="External agent state changed; retry the operation")
        _event(conn, agent_id, owner_id, actor_id, action, {"from": row["status"], "to": new_status})
        updated = conn.execute(
            """SELECT id, owner_user_id, display_name, provider_kind, provider_name,
                      model_name, agent_version, capabilities_json, scopes_json, status,
                      token_prefix, created_at, expires_at, last_used_at, revoked_at
               FROM external_agents WHERE id = ? AND owner_user_id = ?""",
            (agent_id, owner_id),
        ).fetchone()
    return _public_agent(updated)


def rotate_agent_token(
    owner_id: int, actor_id: int, agent_id: str
) -> tuple[dict, str]:
    _require_enabled()
    token = TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)
    now = _utc_now()
    expires = now + timedelta(days=_token_ttl_days())
    with get_connection() as conn:
        row = conn.execute(
            "SELECT status, token_digest FROM external_agents WHERE id = ? AND owner_user_id = ?",
            (agent_id, owner_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="External agent not found")
        if row["status"] != "active":
            raise HTTPException(status_code=409, detail="Only active identities can rotate credentials")
        cursor = conn.execute(
            """UPDATE external_agents SET token_digest = ?, token_prefix = ?,
               expires_at = ?, last_used_at = NULL
               WHERE id = ? AND owner_user_id = ? AND status = 'active'
                 AND token_digest = ?""",
            (_token_digest(token), token[:16], expires, agent_id, owner_id, row["token_digest"]),
        )
        if cursor.rowcount != 1:
            raise HTTPException(status_code=409, detail="External agent state changed; retry token rotation")
        _event(conn, agent_id, owner_id, actor_id, "token_rotated", {
            "previous_token_invalidated_immediately": True,
            "expires_at": expires.isoformat() + "Z",
        })
        updated = conn.execute(
            """SELECT id, owner_user_id, display_name, provider_kind, provider_name,
                      model_name, agent_version, capabilities_json, scopes_json, status,
                      token_prefix, created_at, expires_at, last_used_at, revoked_at
               FROM external_agents WHERE id = ? AND owner_user_id = ?""",
            (agent_id, owner_id),
        ).fetchone()
    return _public_agent(updated), token


def authenticate_external_agent(
    authorization: str | None, required_scope: str = "identity:read"
) -> dict:
    _require_enabled()
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Invalid external agent credentials")
    token = authorization[7:].strip()
    if not token.startswith(TOKEN_PREFIX) or len(token) > 160:
        raise HTTPException(status_code=401, detail="Invalid external agent credentials")
    digest = _token_digest(token)
    now = _utc_now()
    with get_connection() as conn:
        row = conn.execute(
            """SELECT id, owner_user_id, display_name, provider_kind, provider_name,
                      model_name, agent_version, capabilities_json, scopes_json, status,
                      expires_at, revoked_at, token_digest
               FROM external_agents
               WHERE token_digest = ? AND status = 'active' AND expires_at > ?""",
            (digest, now),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="Invalid external agent credentials")
        refreshed = conn.execute(
            """UPDATE external_agents SET last_used_at = ?
               WHERE id = ? AND token_digest = ? AND status = 'active' AND expires_at > ?
               RETURNING id""",
            (now, row["id"], digest, now),
        ).fetchone()
        if not refreshed:
            raise HTTPException(status_code=401, detail="Invalid external agent credentials")
    agent = _public_agent(row)
    if required_scope not in agent["scopes"]:
        raise HTTPException(status_code=403, detail="External agent scope is insufficient")
    # Private in-process binding lets task mutations re-check the exact credential
    # in the same transaction as the state change; it is never serialized.
    agent["_credential_digest"] = row["token_digest"]
    return agent


def create_external_agent_router(get_current_user) -> APIRouter:
    router = APIRouter(prefix="/api/agent-network/v1", tags=["external-agent-network"])

    def owner_id_for(user: dict) -> int:
        return _require_owner(user)

    @router.post("/agents", status_code=201)
    def register_agent(payload: ExternalAgentCreate, current_user=Depends(get_current_user)):
        owner_id = owner_id_for(current_user)
        agent, token = create_agent(owner_id, int(current_user["id"]), payload)
        return {"agent": agent, "token": token, "token_display": "shown_once"}

    @router.get("/agents")
    def get_agents(current_user=Depends(get_current_user)):
        owner_id = owner_id_for(current_user)
        return {"agents": list_agents(owner_id)}

    @router.get("/agents/{agent_id}/events")
    def get_agent_events(agent_id: str, current_user=Depends(get_current_user)):
        owner_id = owner_id_for(current_user)
        return {"events": list_agent_events(owner_id, agent_id)}

    @router.post("/agents/{agent_id}/suspend")
    def suspend_agent(agent_id: str, current_user=Depends(get_current_user)):
        owner_id = owner_id_for(current_user)
        return change_agent_status(owner_id, int(current_user["id"]), agent_id, "suspend")

    @router.post("/agents/{agent_id}/activate")
    def activate_agent(agent_id: str, current_user=Depends(get_current_user)):
        owner_id = owner_id_for(current_user)
        return change_agent_status(owner_id, int(current_user["id"]), agent_id, "activate")

    @router.post("/agents/{agent_id}/revoke")
    def revoke_agent(agent_id: str, current_user=Depends(get_current_user)):
        owner_id = owner_id_for(current_user)
        return change_agent_status(owner_id, int(current_user["id"]), agent_id, "revoke")

    @router.post("/agents/{agent_id}/rotate-token")
    def rotate_token(agent_id: str, current_user=Depends(get_current_user)):
        owner_id = owner_id_for(current_user)
        agent, token = rotate_agent_token(owner_id, int(current_user["id"]), agent_id)
        return {"agent": agent, "token": token, "token_display": "shown_once"}

    @router.get("/agents/me")
    def get_external_agent_identity(authorization: str | None = Header(default=None)):
        agent = authenticate_external_agent(authorization)
        return {
            "id": agent["id"],
            "display_name": agent["display_name"],
            "provider_kind": agent["provider_kind"],
            "provider_name": agent["provider_name"],
            "model_name": agent["model_name"],
            "agent_version": agent["agent_version"],
            "capabilities": agent["capabilities"],
            "scopes": agent["scopes"],
            "status": agent["status"],
            "expires_at": agent["expires_at"],
        }

    return router
