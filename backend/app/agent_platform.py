"""Durable, tenant-scoped agent registry and task queue primitives.

No model calls are made here. This module owns persistence, leases,
idempotency, and auditable task state transitions.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from app.database import get_connection

SUPPORTED_TASK_TYPES = frozenset({"general_research", "research_design", "evidence_assessment"})
DEFAULT_TASK_BUDGET_UNITS = 10


DEFAULT_AGENTS = (
    ("research_orchestrator", "منسق البحث", "research_orchestrator",
     "تفكيك الطلب البحثي إلى مهام محددة وتوجيهها ضمن حدود الصلاحيات والميزانية.", 1, 3),
    ("methodological_reviewer", "المراجع المنهجي", "methodological_reviewer",
     "فحص تصميم الدراسة والعينة والقياس والتحليل والتحيزات المنهجية.", 1, 3),
    ("adversarial_reviewer", "المراجع النقدي المضاد", "adversarial_reviewer",
     "اختبار الادعاءات والافتراضات والبحث عن التفسيرات البديلة ونقاط ضعف الأدلة.", 1, 3),
)


class AgentTaskError(ValueError):
    pass


class IdempotencyConflict(AgentTaskError):
    pass


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _task_dict(row: Any) -> dict:
    item = dict(row)
    for key in ("context_json", "result_json"):
        raw = item.pop(key, None)
        item[key.removesuffix("_json")] = json.loads(raw) if raw else ({} if key == "context_json" else None)
    # Worker identity and caller-supplied idempotency keys are internal metadata.
    item.pop("lease_owner", None)
    item.pop("idempotency_key", None)
    return item


def _event(conn, task_id: str, user_id: int | None, event_type: str,
           from_status: str | None, to_status: str | None, metadata: dict | None = None):
    conn.execute(
        """INSERT INTO agent_task_events
           (task_id, user_id, event_type, from_status, to_status, metadata_json)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (task_id, user_id, event_type, from_status, to_status, _json(metadata or {})),
    )


def seed_default_agents() -> None:
    with get_connection() as conn:
        for agent in DEFAULT_AGENTS:
            conn.execute(
                """INSERT INTO agent_definitions
                   (id, display_name, role, description, instruction_version, enabled, max_attempts)
                   VALUES (?, ?, ?, ?, ?, TRUE, ?)
                   ON CONFLICT (id) DO NOTHING""",
                agent,
            )


def list_agents() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT id, display_name, role, description, instruction_version,
                      enabled, max_attempts
               FROM agent_definitions ORDER BY id"""
        ).fetchall()
    return [dict(row) for row in rows]


def create_task(user_id: int, agent_id: str, task_type: str, objective: str,
                context: dict | None = None, idempotency_key: str | None = None) -> dict:
    objective = (objective or "").strip()
    task_type = (task_type or "").strip()
    if not objective or len(objective) > 4000:
        raise AgentTaskError("Objective must contain 1–4000 characters")
    if task_type not in SUPPORTED_TASK_TYPES:
        raise AgentTaskError("Unsupported task type")
    context = context or {}
    if not isinstance(context, dict) or len(_json(context)) > 12000:
        raise AgentTaskError("Task context must be an object no larger than 12 KB")
    if idempotency_key is not None:
        idempotency_key = idempotency_key.strip()
        if not idempotency_key or len(idempotency_key) > 128:
            raise AgentTaskError("Idempotency key must contain 1–128 characters")

    with get_connection() as conn:
        agent = conn.execute(
            "SELECT id, enabled FROM agent_definitions WHERE id = ?", (agent_id,)
        ).fetchone()
        if not agent or not agent["enabled"]:
            raise AgentTaskError("Agent is unavailable")
        if idempotency_key:
            prior = conn.execute(
                "SELECT * FROM agent_tasks WHERE user_id = ? AND idempotency_key = ?",
                (user_id, idempotency_key),
            ).fetchone()
            if prior:
                existing = _task_dict(prior)
                if (
                    existing["objective"] != objective
                    or existing["agent_id"] != agent_id
                    or existing["task_type"] != task_type
                    or existing["context"] != context
                ):
                    raise IdempotencyConflict("Idempotency key was already used for a different task")
                return existing

        if getattr(conn, "is_postgresql", False):
            # Serialize concurrent submissions for the same account before
            # checking the active queue bound and repeat the idempotency lookup
            # after acquiring the lock. The first lookup is only a fast path;
            # without this second read, two concurrent retries can both miss
            # and the loser can hit the unique key constraint on INSERT.
            conn.execute("SELECT id FROM users WHERE id = ? FOR UPDATE", (user_id,)).fetchone()
            if idempotency_key:
                prior = conn.execute(
                    "SELECT * FROM agent_tasks WHERE user_id = ? AND idempotency_key = ?",
                    (user_id, idempotency_key),
                ).fetchone()
                if prior:
                    existing = _task_dict(prior)
                    if (
                        existing["objective"] != objective
                        or existing["agent_id"] != agent_id
                        or existing["task_type"] != task_type
                        or existing["context"] != context
                    ):
                        raise IdempotencyConflict(
                            "Idempotency key was already used for a different task"
                        )
                    return existing

        active_count = conn.execute(
            """SELECT COUNT(*) AS active_count FROM agent_tasks
               WHERE user_id = ? AND status IN ('queued', 'running')""",
            (user_id,),
        ).fetchone()["active_count"]
        if active_count >= 5:
            raise AgentTaskError(
                "You already have 5 queued or running tasks. Complete or cancel one before submitting another."
            )

        task_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO agent_tasks
               (id, user_id, agent_id, task_type, objective, context_json,
                status, priority, attempt_count, max_attempts, budget_units, budget_units_used, idempotency_key)
               VALUES (?, ?, ?, ?, ?, ?, 'queued', 0, 0, 3, ?, 0, ?)""",
            (task_id, user_id, agent_id, task_type, objective, _json(context),
             DEFAULT_TASK_BUDGET_UNITS, idempotency_key),
        )
        _event(conn, task_id, user_id, "created", None, "queued",
               {"agent_id": agent_id, "task_type": task_type})
        row = conn.execute("SELECT * FROM agent_tasks WHERE id = ?", (task_id,)).fetchone()
    return _task_dict(row)


def list_tasks(user_id: int, limit: int = 20, status: str | None = None) -> list[dict]:
    limit = max(1, min(int(limit), 50))
    with get_connection() as conn:
        if status:
            rows = conn.execute(
                """SELECT * FROM agent_tasks WHERE user_id = ? AND status = ?
                   ORDER BY created_at DESC LIMIT ?""",
                (user_id, status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT * FROM agent_tasks WHERE user_id = ?
                   ORDER BY created_at DESC LIMIT ?""",
                (user_id, limit),
            ).fetchall()
    return [_task_dict(row) for row in rows]


def get_task(user_id: int, task_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM agent_tasks WHERE id = ? AND user_id = ?", (task_id, user_id)
        ).fetchone()
    return _task_dict(row) if row else None


def cancel_task(user_id: int, task_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT status FROM agent_tasks WHERE id = ? AND user_id = ?", (task_id, user_id)
        ).fetchone()
        if not row:
            return None
        old_status = row["status"]
        if old_status in ("succeeded", "failed", "cancelled", "expired", "rejected"):
            return get_task(user_id, task_id)
        updated = conn.execute(
            """UPDATE agent_tasks SET status = 'cancelled', lease_owner = NULL,
                      lease_expires_at = NULL, updated_at = CURRENT_TIMESTAMP,
                      completed_at = CURRENT_TIMESTAMP
               WHERE id = ? AND user_id = ? AND status = ?
               RETURNING *""",
            (task_id, user_id, old_status),
        ).fetchone()
        if not updated:
            current = conn.execute(
                "SELECT * FROM agent_tasks WHERE id = ? AND user_id = ?", (task_id, user_id)
            ).fetchone()
            return _task_dict(current) if current else None
        _event(conn, task_id, user_id, "cancelled", old_status, "cancelled")
        row = updated
    return _task_dict(row)


def list_task_events(user_id: int, task_id: str) -> list[dict] | None:
    with get_connection() as conn:
        owned = conn.execute(
            "SELECT id FROM agent_tasks WHERE id = ? AND user_id = ?", (task_id, user_id)
        ).fetchone()
        if not owned:
            return None
        rows = conn.execute(
            """SELECT event_type, from_status, to_status, metadata_json, created_at
               FROM agent_task_events WHERE task_id = ? AND user_id = ?
               ORDER BY id ASC""",
            (task_id, user_id),
        ).fetchall()
    events = []
    for row in rows:
        metadata = json.loads(row["metadata_json"] or "{}")
        metadata.pop("worker_id", None)
        events.append({
            "event_type": row["event_type"],
            "from_status": row["from_status"],
            "to_status": row["to_status"],
            "metadata": metadata,
            "created_at": row["created_at"],
        })
    return events




def append_collaboration_message(user_id: int, task_id: str, content: str) -> dict | None:
    """Append a researcher message to the task's durable, tenant-scoped event log."""
    content = (content or "").strip()
    if not content or len(content) > 6000:
        raise AgentTaskError("Message must contain 1–6000 characters")
    with get_connection() as conn:
        row = conn.execute(
            "SELECT status FROM agent_tasks WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        ).fetchone()
        if not row:
            return None
        _event(
            conn, task_id, user_id, "collaboration_message",
            row["status"], row["status"],
            {"actor": "user", "actor_label": "الباحث",
             "message_type": "human_message", "content": content},
        )
        stored = conn.execute(
            """SELECT event_type, from_status, to_status, metadata_json, created_at
               FROM agent_task_events
               WHERE task_id = ? AND user_id = ? AND event_type = 'collaboration_message'
               ORDER BY id DESC LIMIT 1""",
            (task_id, user_id),
        ).fetchone()
    metadata = json.loads(stored["metadata_json"] or "{}")
    return {
        "event_type": stored["event_type"], "from_status": stored["from_status"],
        "to_status": stored["to_status"], "metadata": metadata,
        "created_at": stored["created_at"],
    }


def record_collaboration_handoff(
    user_id: int, parent_task_id: str, child_task_id: str, objective: str,
) -> bool:
    """Record an explicit parent-to-follow-up task handoff without claiming execution."""
    with get_connection() as conn:
        parent_query = "SELECT status FROM agent_tasks WHERE id = ? AND user_id = ?"
        if getattr(conn, "is_postgresql", False):
            # Serialize concurrent retries on the same parent before checking
            # whether this child handoff has already been appended.
            parent_query += " FOR UPDATE"
        parent = conn.execute(
            parent_query, (parent_task_id, user_id)
        ).fetchone()
        child = conn.execute(
            "SELECT id FROM agent_tasks WHERE id = ? AND user_id = ?",
            (child_task_id, user_id),
        ).fetchone()
        if not parent or not child:
            return False
        # A retried HTTP request can resolve to the same child task through
        # create_task idempotency. Do not append a second handoff event for it.
        existing_events = conn.execute(
            """SELECT metadata_json FROM agent_task_events
               WHERE task_id = ? AND user_id = ? AND event_type = 'collaboration_handoff'
               ORDER BY id DESC""",
            (parent_task_id, user_id),
        ).fetchall()
        for existing in existing_events:
            metadata = json.loads(existing["metadata_json"] or "{}")
            if metadata.get("child_task_id") == child_task_id:
                return True
        _event(
            conn, parent_task_id, user_id, "collaboration_handoff",
            parent["status"], parent["status"],
            {"actor": "user", "actor_label": "الباحث",
             "child_task_id": child_task_id, "objective": objective[:4000],
             "handoff_status": "queued_not_executed"},
        )
    return True



def append_external_agent_response(
    user_id: int,
    task_id: str,
    provider: str,
    agent_name: str,
    model: str | None,
    role: str,
    content: str,
    sources: list[str] | None = None,
) -> dict | None:
    """Append a manually imported external-agent response as untrusted audit data.

    This path performs no provider/API call. Provider, agent, model, and source
    labels are researcher-supplied claims and are deliberately marked unverified.
    """
    provider = (provider or "").strip()
    agent_name = (agent_name or "").strip()
    model = (model or "").strip() or None
    role = (role or "").strip()
    content = (content or "").strip()
    allowed_roles = {
        "research",
        "methodological_review",
        "adversarial_review",
        "literature_search",
        "other",
    }
    if not provider or len(provider) > 80:
        raise AgentTaskError("External provider label must contain 1–80 characters")
    if not agent_name or len(agent_name) > 120:
        raise AgentTaskError("External agent name must contain 1–120 characters")
    if model is not None and len(model) > 120:
        raise AgentTaskError("External model label cannot exceed 120 characters")
    if role not in allowed_roles:
        raise AgentTaskError("Unsupported external agent role")
    if not content or len(content) > 12000:
        raise AgentTaskError("External response must contain 1–12000 characters")
    if sources is None:
        sources = []
    if not isinstance(sources, list) or len(sources) > 20:
        raise AgentTaskError("External response accepts at most 20 source references")
    cleaned_sources = []
    for source in sources:
        if not isinstance(source, str):
            raise AgentTaskError("Each external source reference must be text")
        reference = source.strip()
        if not reference or len(reference) > 2000:
            raise AgentTaskError("Each external source reference must contain 1–2000 characters")
        cleaned_sources.append(reference)

    metadata = {
        "actor": "external_agent",
        "actor_label": f"{provider} · {agent_name}",
        "provider": provider,
        "agent_name": agent_name,
        "model": model,
        "role": role,
        "content": content,
        "sources": cleaned_sources,
        "source_origin": "researcher_manual_import",
        "identity_status": "user_declared_unverified",
        "content_trust": "untrusted_external_input",
        "provider_api_called": False,
    }
    with get_connection() as conn:
        row = conn.execute(
            "SELECT status FROM agent_tasks WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        ).fetchone()
        if not row:
            return None
        _event(
            conn, task_id, user_id, "external_agent_response",
            row["status"], row["status"], metadata,
        )
    return {"event_type": "external_agent_response", "metadata": metadata, "saved": True}


def claim_next_task(worker_id: str, lease_seconds: int = 90,
                    task_types: tuple[str, ...] | None = None) -> dict | None:
    """Atomically claim one task; PostgreSQL uses row locks and SKIP LOCKED."""
    worker_id = (worker_id or "").strip()
    if not worker_id or len(worker_id) > 120:
        raise AgentTaskError("Worker identity is required")
    lease_seconds = max(15, min(int(lease_seconds), 600))
    if task_types is not None:
        task_types = tuple(dict.fromkeys(
            task_type.strip() for task_type in task_types
            if isinstance(task_type, str) and task_type.strip()
        ))
        if not task_types:
            return None
    with get_connection() as conn:
        is_postgresql = getattr(conn, "is_postgresql", False)
        lease_clock = "clock_timestamp()" if is_postgresql else "CURRENT_TIMESTAMP"
        expired_rows = conn.execute(
            f"""SELECT id, user_id, attempt_count, max_attempts FROM agent_tasks
               WHERE status = 'running' AND lease_expires_at < {lease_clock}"""
        ).fetchall()
        for expired in expired_rows:
            recovered_status = "failed" if expired["attempt_count"] >= expired["max_attempts"] else "queued"
            cursor = conn.execute(
                f"""UPDATE agent_tasks SET status = ?, lease_owner = NULL,
                          lease_expires_at = NULL, error_code = 'lease_expired',
                          updated_at = CURRENT_TIMESTAMP,
                          completed_at = CASE WHEN ? = 'failed' THEN CURRENT_TIMESTAMP ELSE NULL END
                   WHERE id = ? AND status = 'running'
                     AND lease_expires_at < {lease_clock}""",
                (recovered_status, recovered_status, expired["id"]),
            )
            if cursor.rowcount == 1:
                _event(conn, expired["id"], expired["user_id"], "lease_expired",
                       "running", recovered_status,
                       {"attempt": expired["attempt_count"]})
        if is_postgresql:
            type_filter = ""
            type_params: tuple[str, ...] = ()
            if task_types is not None:
                type_filter = " AND task_type IN (" + ", ".join("?" for _ in task_types) + ")"
                type_params = task_types
            row = conn.execute(
                f"""WITH candidate AS (
                       SELECT id FROM agent_tasks WHERE status = 'queued' AND attempt_count < max_attempts
                         {type_filter}
                       ORDER BY priority DESC, created_at ASC LIMIT 1 FOR UPDATE SKIP LOCKED
                   )
                   UPDATE agent_tasks AS task
                   SET status = 'running', attempt_count = task.attempt_count + 1,
                       lease_owner = ?, lease_expires_at = clock_timestamp() + (? * INTERVAL '1 second'),
                       updated_at = CURRENT_TIMESTAMP
                   FROM candidate WHERE task.id = candidate.id RETURNING task.*""",
                (*type_params, worker_id, lease_seconds),
            ).fetchone()
        else:
            type_filter = ""
            type_params: tuple[str, ...] = ()
            if task_types is not None:
                type_filter = " AND task_type IN (" + ", ".join("?" for _ in task_types) + ")"
                type_params = task_types
            row = conn.execute(
                f"""UPDATE agent_tasks SET status = 'running', attempt_count = attempt_count + 1,
                       lease_owner = ?, lease_expires_at = datetime('now', '+' || ? || ' seconds'),
                       updated_at = CURRENT_TIMESTAMP
                   WHERE id = (
                       SELECT id FROM agent_tasks WHERE status = 'queued'
                         AND attempt_count < max_attempts {type_filter}
                       ORDER BY priority DESC, created_at ASC LIMIT 1
                   ) RETURNING *""",
                (worker_id, lease_seconds, *type_params),
            ).fetchone()
        if not row:
            return None
        _event(conn, row["id"], row["user_id"], "claimed", "queued", "running",
               {"worker_id": worker_id, "attempt": row["attempt_count"]})
    return _task_dict(row)


def heartbeat_task(task_id: str, worker_id: str, lease_seconds: int = 90) -> bool:
    lease_seconds = max(15, min(int(lease_seconds), 600))
    with get_connection() as conn:
        if getattr(conn, "is_postgresql", False):
            cursor = conn.execute(
                """UPDATE agent_tasks SET lease_expires_at = clock_timestamp() + (? * INTERVAL '1 second'),
                          updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND status = 'running' AND lease_owner = ?
                     AND lease_expires_at >= clock_timestamp()""",
                (lease_seconds, task_id, worker_id),
            )
        else:
            cursor = conn.execute(
                """UPDATE agent_tasks SET lease_expires_at = datetime('now', '+' || ? || ' seconds'),
                          updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND status = 'running' AND lease_owner = ?
                     AND lease_expires_at >= CURRENT_TIMESTAMP""",
                (lease_seconds, task_id, worker_id),
            )
        return cursor.rowcount == 1


def finish_task(task_id: str, worker_id: str, result: dict) -> bool:
    if not isinstance(result, dict) or len(_json(result)) > 24000:
        raise AgentTaskError("Task result must be an object no larger than 24 KB")
    with get_connection() as conn:
        lease_clock = "clock_timestamp()" if getattr(conn, "is_postgresql", False) else "CURRENT_TIMESTAMP"
        row = conn.execute(
            f"""UPDATE agent_tasks SET status = 'succeeded', result_json = ?,
                      lease_owner = NULL, lease_expires_at = NULL,
                      updated_at = CURRENT_TIMESTAMP, completed_at = CURRENT_TIMESTAMP
               WHERE id = ? AND status = 'running' AND lease_owner = ?
                     AND lease_expires_at >= {lease_clock}
               RETURNING user_id""",
            (_json(result), task_id, worker_id),
        ).fetchone()
        if not row:
            return False
        _event(conn, task_id, row["user_id"], "succeeded", "running", "succeeded",
               {"result_keys": sorted(result.keys())})
        return True


def fail_task(task_id: str, worker_id: str, error_code: str, retryable: bool = True) -> bool:
    error_code = (error_code or "worker_error")[:80]
    with get_connection() as conn:
        lease_clock = "clock_timestamp()" if getattr(conn, "is_postgresql", False) else "CURRENT_TIMESTAMP"
        row = conn.execute(
            f"""SELECT user_id, attempt_count, max_attempts FROM agent_tasks
               WHERE id = ? AND status = 'running' AND lease_owner = ?
                 AND lease_expires_at >= {lease_clock}""",
            (task_id, worker_id),
        ).fetchone()
        if not row:
            return False
        new_status = "queued" if retryable and row["attempt_count"] < row["max_attempts"] else "failed"
        cursor = conn.execute(
            f"""UPDATE agent_tasks SET status = ?, error_code = ?, lease_owner = NULL,
                      lease_expires_at = NULL, updated_at = CURRENT_TIMESTAMP,
                      completed_at = CASE WHEN ? = 'failed' THEN CURRENT_TIMESTAMP ELSE NULL END
               WHERE id = ? AND status = 'running' AND lease_owner = ? AND attempt_count = ?
                 AND lease_expires_at >= {lease_clock}""",
            (new_status, error_code, new_status, task_id, worker_id, row["attempt_count"]),
        )
        if cursor.rowcount != 1:
            return False
        _event(conn, task_id, row["user_id"],
               "failed" if new_status == "failed" else "retry_scheduled",
               "running", new_status, {"error_code": error_code})
        return True



def reserve_task_budget_unit(task_id: str, worker_id: str) -> dict:
    """Atomically reserve one generation-call unit before contacting a provider."""
    with get_connection() as conn:
        lease_clock = "clock_timestamp()" if getattr(conn, "is_postgresql", False) else "CURRENT_TIMESTAMP"
        row = conn.execute(
            f"""UPDATE agent_tasks
               SET budget_units_used = budget_units_used + 1,
                   updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND status = 'running' AND lease_owner = ?
                 AND lease_expires_at >= {lease_clock}
                 AND budget_units_used < budget_units
               RETURNING user_id, budget_units_used, budget_units""",
            (task_id, worker_id),
        ).fetchone()
        if row:
            _event(
                conn, task_id, row["user_id"], "budget_unit_reserved",
                "running", "running",
                {"used": row["budget_units_used"], "limit": row["budget_units"]},
            )
            return {
                "reserved": True,
                "used": row["budget_units_used"],
                "limit": row["budget_units"],
            }

        state = conn.execute(
            f"""SELECT status, lease_owner, lease_expires_at < {lease_clock} AS lease_expired,
                      budget_units, budget_units_used
               FROM agent_tasks WHERE id = ?""",
            (task_id,),
        ).fetchone()
        if not state:
            return {"reserved": False, "reason": "task_missing"}
        if (state["status"] != "running" or state["lease_owner"] != worker_id
                or state["lease_expired"]):
            reason = "lease_lost"
        else:
            reason = "budget_exhausted"
        return {
            "reserved": False,
            "reason": reason,
            "used": state["budget_units_used"],
            "limit": state["budget_units"],
        }
