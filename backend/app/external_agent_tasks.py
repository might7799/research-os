"""Bounded pull-based task protocol for authenticated external agents.

Tasks are isolated from the internal worker queue and are explicitly assigned
to one owner-managed external identity. No model/provider execution occurs here.
"""
from __future__ import annotations

import json
import secrets
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.database import get_connection
from app.external_agents import (
    _require_owner,
    _utc_now,
    authenticate_external_agent,
)

LEASE_SECONDS = 120
MAX_LEASE_SECONDS = 300
MAX_CONTEXT_BYTES = 12_000
MAX_RESULT_BYTES = 24_000

CAPABILITY_TASK_TYPES = {
    "research.literature_review": frozenset({"general_research"}),
    "research.methodology_review": frozenset({"research_design"}),
    "research.evidence_audit": frozenset({"evidence_assessment"}),
}

TASK_TYPES = frozenset().union(*CAPABILITY_TASK_TYPES.values())


class ExternalTaskCreate(BaseModel):
    task_type: Literal["general_research", "research_design", "evidence_assessment"]
    objective: str = Field(min_length=1, max_length=4000)
    context: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    model_config = ConfigDict(extra="forbid")


class ExternalTaskHeartbeat(BaseModel):
    lease_seconds: int = Field(default=LEASE_SECONDS, ge=15, le=MAX_LEASE_SECONDS)

    model_config = ConfigDict(extra="forbid")


class ExternalTaskResult(BaseModel):
    status: Literal["succeeded", "failed"]
    result: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = Field(default=None, max_length=80)

    model_config = ConfigDict(extra="forbid")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _task_dict(row: Any) -> dict:
    item = dict(row)
    item["context"] = json.loads(item.pop("context_json") or "{}")
    raw_result = item.pop("result_json", None)
    item["result"] = json.loads(raw_result) if raw_result else None
    item.pop("idempotency_key", None)
    return item


def _event(conn, task_id: str, owner_id: int, agent_id: str,
           event_type: str, metadata: dict | None = None) -> None:
    conn.execute(
        """INSERT INTO external_agent_task_events
           (task_id, owner_user_id, external_agent_id, event_type, metadata_json)
           VALUES (?, ?, ?, ?, ?)""",
        (task_id, owner_id, agent_id, event_type, _json(metadata or {})),
    )


def _lock_active_credential(conn, agent: dict) -> None:
    query = """SELECT status, token_digest FROM external_agents
               WHERE id = ? AND owner_user_id = ? AND expires_at > ?"""
    if getattr(conn, "is_postgresql", False):
        query += " FOR UPDATE"
    row = conn.execute(
        query, (agent["id"], agent["owner_user_id"], _utc_now())
    ).fetchone()
    expected = agent.get("_credential_digest") or ""
    actual = (row["token_digest"] or "") if row else ""
    if (not row or row["status"] != "active" or not actual
            or not expected or not secrets.compare_digest(actual, expected)):
        raise HTTPException(status_code=401, detail="External agent credential is no longer active")


def _allowed_task_types(agent: dict) -> tuple[str, ...]:
    capabilities = set(agent.get("capabilities") or [])
    allowed = sorted({
        task_type
        for capability, task_types in CAPABILITY_TASK_TYPES.items()
        if capability in capabilities
        for task_type in task_types
    })
    return tuple(allowed)


def create_external_task(owner_id: int, agent_id: str,
                         payload: ExternalTaskCreate) -> dict:
    objective = payload.objective.strip()
    context_json = _json(payload.context)
    if not objective:
        raise HTTPException(status_code=422, detail="Task objective must not be blank")
    if len(context_json.encode("utf-8")) > MAX_CONTEXT_BYTES:
        raise HTTPException(status_code=422, detail="Task context exceeds 12 KB")
    if payload.task_type not in TASK_TYPES:
        raise HTTPException(status_code=422, detail="Unsupported task type")

    with get_connection() as conn:
        agent = conn.execute(
            """SELECT id, status, capabilities_json FROM external_agents
               WHERE id = ? AND owner_user_id = ?""",
            (agent_id, owner_id),
        ).fetchone()
        if not agent:
            raise HTTPException(status_code=404, detail="External agent not found")
        if agent["status"] != "active":
            raise HTTPException(status_code=409, detail="External agent is not active")
        capabilities = set(json.loads(agent["capabilities_json"] or "[]"))
        allowed = {
            task_type
            for capability, task_types in CAPABILITY_TASK_TYPES.items()
            if capability in capabilities
            for task_type in task_types
        }
        if payload.task_type not in allowed:
            raise HTTPException(status_code=403, detail="Agent capability does not permit this task type")

        if getattr(conn, "is_postgresql", False):
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(?)::bigint)",
                (f"external-agent-queue:{agent_id}",),
            )
        if payload.idempotency_key:
            prior = conn.execute(
                """SELECT * FROM external_agent_tasks
                   WHERE owner_user_id = ? AND external_agent_id = ? AND idempotency_key = ?""",
                (owner_id, agent_id, payload.idempotency_key),
            ).fetchone()
            if prior:
                existing = _task_dict(prior)
                if (existing["objective"] != objective
                        or existing["task_type"] != payload.task_type
                        or existing["context"] != payload.context):
                    raise HTTPException(status_code=409, detail="Idempotency key was used with different task content")
                return existing

        active_count = conn.execute(
            """SELECT COUNT(*) AS total FROM external_agent_tasks
               WHERE owner_user_id = ? AND external_agent_id = ?
                 AND status IN ('queued', 'running')""",
            (owner_id, agent_id),
        ).fetchone()["total"]
        if active_count >= 20:
            raise HTTPException(status_code=429, detail="External agent queue is full")

        task_id = str(uuid.uuid4())
        inserted = conn.execute(
            """INSERT INTO external_agent_tasks
               (id, owner_user_id, external_agent_id, task_type, objective,
                context_json, status, idempotency_key)
               VALUES (?, ?, ?, ?, ?, ?, 'queued', ?)
               ON CONFLICT(owner_user_id, external_agent_id, idempotency_key) DO NOTHING
               RETURNING *""",
            (task_id, owner_id, agent_id, payload.task_type, objective,
             context_json, payload.idempotency_key),
        ).fetchone()
        if not inserted:
            prior = conn.execute(
                """SELECT * FROM external_agent_tasks
                   WHERE owner_user_id = ? AND external_agent_id = ? AND idempotency_key = ?""",
                (owner_id, agent_id, payload.idempotency_key),
            ).fetchone()
            if not prior:
                raise HTTPException(status_code=409, detail="Task creation conflicted; retry the request")
            existing = _task_dict(prior)
            if (existing["objective"] != objective
                    or existing["task_type"] != payload.task_type
                    or existing["context"] != payload.context):
                raise HTTPException(status_code=409, detail="Idempotency key was used with different task content")
            return existing
        _event(conn, task_id, owner_id, agent_id, "created", {"task_type": payload.task_type})
        row = inserted
    return _task_dict(row)


def claim_external_task(agent: dict, lease_seconds: int = LEASE_SECONDS,
                        task_id: str | None = None) -> dict | None:
    allowed_types = _allowed_task_types(agent)
    if not allowed_types:
        return None
    lease_seconds = max(15, min(int(lease_seconds), MAX_LEASE_SECONDS))
    agent_id = agent["id"]
    owner_id = int(agent["owner_user_id"])
    with get_connection() as conn:
        is_postgresql = getattr(conn, "is_postgresql", False)
        _lock_active_credential(conn, agent)
        lease_clock = "clock_timestamp()" if is_postgresql else "CURRENT_TIMESTAMP"
        exhausted = conn.execute(
            f"""UPDATE external_agent_tasks
                SET status = 'failed', error_code = 'lease_expired_max_attempts',
                    lease_expires_at = NULL, updated_at = CURRENT_TIMESTAMP,
                    completed_at = CURRENT_TIMESTAMP
                WHERE external_agent_id = ? AND owner_user_id = ?
                  AND status = 'running' AND attempt_count >= max_attempts
                  AND lease_expires_at < {lease_clock}
                RETURNING id""",
            (agent_id, owner_id),
        ).fetchall()
        for expired in exhausted:
            _event(conn, expired["id"], owner_id, agent_id, "failed",
                   {"error_code": "lease_expired_max_attempts"})
        if is_postgresql:
            placeholders = ", ".join("?" for _ in allowed_types)
            task_filter = " AND id = ?" if task_id else ""
            row = conn.execute(
                f"""WITH candidate AS (
                       SELECT id FROM external_agent_tasks
                       WHERE external_agent_id = ? AND owner_user_id = ?
                         AND task_type IN ({placeholders}){task_filter}
                         AND attempt_count < max_attempts
                         AND (status = 'queued'
                              OR (status = 'running' AND lease_expires_at < clock_timestamp()))
                       ORDER BY created_at ASC
                       LIMIT 1 FOR UPDATE SKIP LOCKED
                   )
                   UPDATE external_agent_tasks AS task
                   SET status = 'running', attempt_count = task.attempt_count + 1,
                       lease_expires_at = clock_timestamp() + (? * INTERVAL '1 second'),
                       updated_at = CURRENT_TIMESTAMP
                   FROM candidate WHERE task.id = candidate.id
                   RETURNING task.*""",
                (agent_id, owner_id, *allowed_types, *((task_id,) if task_id else ()), lease_seconds),
            ).fetchone()
        else:
            placeholders = ", ".join("?" for _ in allowed_types)
            task_filter = " AND id = ?" if task_id else ""
            row = conn.execute(
                f"""UPDATE external_agent_tasks
                   SET status = 'running', attempt_count = attempt_count + 1,
                       lease_expires_at = datetime('now', '+' || ? || ' seconds'),
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = (
                       SELECT id FROM external_agent_tasks
                       WHERE external_agent_id = ? AND owner_user_id = ?
                         AND task_type IN ({placeholders}){task_filter}
                         AND attempt_count < max_attempts
                         AND (status = 'queued'
                              OR (status = 'running' AND lease_expires_at < CURRENT_TIMESTAMP))
                       ORDER BY created_at ASC LIMIT 1
                   ) RETURNING *""",
                (lease_seconds, agent_id, owner_id, *allowed_types, *((task_id,) if task_id else ())),
            ).fetchone()
        if not row:
            return None
        _event(conn, row["id"], owner_id, agent_id, "claimed",
               {"attempt": row["attempt_count"], "lease_seconds": lease_seconds})
    return _task_dict(row)


def heartbeat_external_task(agent: dict, task_id: str,
                            lease_seconds: int = LEASE_SECONDS) -> bool:
    lease_seconds = max(15, min(int(lease_seconds), MAX_LEASE_SECONDS))
    with get_connection() as conn:
        _lock_active_credential(conn, agent)
        if getattr(conn, "is_postgresql", False):
            cursor = conn.execute(
                """UPDATE external_agent_tasks
                   SET lease_expires_at = clock_timestamp() + (? * INTERVAL '1 second'),
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND external_agent_id = ? AND owner_user_id = ?
                     AND status = 'running' AND lease_expires_at >= clock_timestamp()""",
                (lease_seconds, task_id, agent["id"], agent["owner_user_id"]),
            )
        else:
            cursor = conn.execute(
                """UPDATE external_agent_tasks
                   SET lease_expires_at = datetime('now', '+' || ? || ' seconds'),
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND external_agent_id = ? AND owner_user_id = ?
                     AND status = 'running' AND lease_expires_at >= CURRENT_TIMESTAMP""",
                (lease_seconds, task_id, agent["id"], agent["owner_user_id"]),
            )
        if cursor.rowcount != 1:
            return False
        _event(conn, task_id, int(agent["owner_user_id"]), agent["id"],
               "heartbeat", {"lease_seconds": lease_seconds})
    return True


def submit_external_task_result(agent: dict, task_id: str,
                                payload: ExternalTaskResult) -> bool:
    result_json = _json(payload.result)
    if len(result_json.encode("utf-8")) > MAX_RESULT_BYTES:
        raise HTTPException(status_code=422, detail="Task result exceeds 24 KB")
    if payload.status == "failed" and not payload.error_code:
        raise HTTPException(status_code=422, detail="A failure result requires an error_code")
    if payload.status == "succeeded" and payload.error_code:
        raise HTTPException(status_code=422, detail="A successful result cannot include an error_code")

    with get_connection() as conn:
        _lock_active_credential(conn, agent)
        lease_clock = "clock_timestamp()" if getattr(conn, "is_postgresql", False) else "CURRENT_TIMESTAMP"
        row = conn.execute(
            f"""UPDATE external_agent_tasks
                SET status = ?, result_json = ?, error_code = ?,
                    lease_expires_at = NULL, updated_at = CURRENT_TIMESTAMP,
                    completed_at = CURRENT_TIMESTAMP
                WHERE id = ? AND external_agent_id = ? AND owner_user_id = ?
                  AND status = 'running' AND lease_expires_at >= {lease_clock}
                RETURNING id""",
            (payload.status, result_json, payload.error_code, task_id,
             agent["id"], agent["owner_user_id"]),
        ).fetchone()
        if not row:
            return False
        _event(conn, task_id, int(agent["owner_user_id"]), agent["id"],
               payload.status, {"result_keys": sorted(payload.result.keys()),
                                 "error_code": payload.error_code})
    return True


def cancel_external_task(owner_id: int, task_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            """UPDATE external_agent_tasks
               SET status = 'cancelled', lease_expires_at = NULL,
                   updated_at = CURRENT_TIMESTAMP, completed_at = CURRENT_TIMESTAMP
               WHERE id = ? AND owner_user_id = ?
                 AND status IN ('queued', 'running')
               RETURNING *""",
            (task_id, owner_id),
        ).fetchone()
        if not row:
            exists = conn.execute(
                "SELECT id FROM external_agent_tasks WHERE id = ? AND owner_user_id = ?",
                (task_id, owner_id),
            ).fetchone()
            if not exists:
                return None
            raise HTTPException(status_code=409, detail="Only queued or running tasks can be cancelled")
        _event(conn, task_id, owner_id, row["external_agent_id"], "cancelled", {})
    return _task_dict(row)


def get_external_task(owner_id: int, task_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            """SELECT * FROM external_agent_tasks
               WHERE id = ? AND owner_user_id = ?""",
            (task_id, owner_id),
        ).fetchone()
    return _task_dict(row) if row else None


def list_external_task_events(owner_id: int, task_id: str) -> list[dict] | None:
    with get_connection() as conn:
        owned = conn.execute(
            """SELECT id FROM external_agent_tasks
               WHERE id = ? AND owner_user_id = ?""",
            (task_id, owner_id),
        ).fetchone()
        if not owned:
            return None
        rows = conn.execute(
            """SELECT event_type, metadata_json, created_at
               FROM external_agent_task_events
               WHERE task_id = ? AND owner_user_id = ?
               ORDER BY id ASC""",
            (task_id, owner_id),
        ).fetchall()
    return [
        {"event_type": row["event_type"],
         "metadata": json.loads(row["metadata_json"] or "{}"),
         "created_at": row["created_at"]}
        for row in rows
    ]


def create_external_agent_tasks_router(get_current_user) -> APIRouter:
    router = APIRouter(prefix="/api/agent-network/v1", tags=["external-agent-tasks"])

    @router.post("/agents/{agent_id}/tasks", status_code=201)
    def create_task(agent_id: str, payload: ExternalTaskCreate,
                    current_user=Depends(get_current_user)):
        owner_id = _require_owner(current_user)
        return create_external_task(owner_id, agent_id, payload)

    @router.post("/tasks/{task_id}/cancel")
    def cancel_task(task_id: str, current_user=Depends(get_current_user)):
        owner_id = _require_owner(current_user)
        task = cancel_external_task(owner_id, task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        return task

    @router.get("/tasks/{task_id}")
    def get_task(task_id: str, current_user=Depends(get_current_user)):
        owner_id = _require_owner(current_user)
        task = get_external_task(owner_id, task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        return task

    @router.get("/tasks/{task_id}/events")
    def get_task_events(task_id: str, current_user=Depends(get_current_user)):
        owner_id = _require_owner(current_user)
        events = list_external_task_events(owner_id, task_id)
        if events is None:
            raise HTTPException(status_code=404, detail="Task not found")
        return {"events": events}

    @router.post("/tasks/claim")
    def claim_task(payload: dict | None = None,
                   authorization: str | None = Header(default=None)):
        agent = authenticate_external_agent(authorization, required_scope="tasks:claim")
        requested_task_id = (payload or {}).get("task_id")
        if requested_task_id is not None and (
                not isinstance(requested_task_id, str) or not requested_task_id.strip()
                or len(requested_task_id) > 64):
            raise HTTPException(status_code=422, detail="task_id must be a non-empty identifier")
        return {"task": claim_external_task(agent, task_id=requested_task_id)}

    @router.post("/tasks/{task_id}/heartbeat")
    def heartbeat_task(task_id: str, payload: ExternalTaskHeartbeat,
                       authorization: str | None = Header(default=None)):
        agent = authenticate_external_agent(authorization, required_scope="tasks:heartbeat")
        if not heartbeat_external_task(agent, task_id, payload.lease_seconds):
            raise HTTPException(status_code=409, detail="Task lease is missing, expired, or not owned by this agent")
        return {"ok": True}

    @router.post("/tasks/{task_id}/result")
    def submit_result(task_id: str, payload: ExternalTaskResult,
                      authorization: str | None = Header(default=None)):
        agent = authenticate_external_agent(authorization, required_scope="tasks:submit")
        if not submit_external_task_result(agent, task_id, payload):
            raise HTTPException(status_code=409, detail="Task lease is missing, expired, or not owned by this agent")
        return {"ok": True, "status": payload.status}

    return router
