"""Durable tenant-scoped review runs and append-only agent checkpoints."""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from app.database import get_connection

WORKFLOW_VERSION = "role-separated-review-v2"
MAX_OUTPUT = 24000


def _json(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, separators=(",", ":"))


def create_review_run(task: dict, worker_id: str) -> str:
    task_id, user_id = str(task["id"]), int(task["user_id"])
    attempt = int(task["attempt_count"])
    worker_id = (worker_id or "").strip()
    if not worker_id or len(worker_id) > 120:
        raise ValueError("A valid worker identity is required")
    with get_connection() as conn:
        clock = "clock_timestamp()" if getattr(conn, "is_postgresql", False) else "CURRENT_TIMESTAMP"
        valid = conn.execute(
            f"""SELECT id FROM agent_tasks WHERE id = ? AND user_id = ?
                AND status = 'running' AND lease_owner = ? AND lease_expires_at >= {clock}""",
            (task_id, user_id, worker_id),
        ).fetchone()
        if not valid:
            raise RuntimeError("Cannot create a review run without a valid task lease")
        existing = conn.execute(
            "SELECT id FROM agent_review_runs WHERE task_id = ? AND attempt_number = ?",
            (task_id, attempt),
        ).fetchone()
        if existing:
            return existing["id"]
        run_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO agent_review_runs
               (id, task_id, user_id, worker_id, attempt_number, workflow_version, status)
               VALUES (?, ?, ?, ?, ?, ?, 'running')""",
            (run_id, task_id, user_id, worker_id, attempt, WORKFLOW_VERSION),
        )
        return run_id


def record_review_checkpoint(
    review_run_id: str, task_id: str, user_id: int, worker_id: str,
    sequence: int, agent_id: str, role: str, prompt: str,
    system_instruction: str, output_text: str, provider: str | None,
    model: str | None, metadata: dict | None = None,
) -> bool:
    if sequence < 1 or sequence > 10:
        raise ValueError("Checkpoint sequence must be between 1 and 10")
    if not isinstance(output_text, str) or not output_text.strip() or len(output_text) > MAX_OUTPUT:
        raise ValueError("Checkpoint output must contain 1–24000 characters")
    digest = hashlib.sha256(
        (system_instruction + "\n\n" + prompt).encode("utf-8")
    ).hexdigest()
    with get_connection() as conn:
        clock = "clock_timestamp()" if getattr(conn, "is_postgresql", False) else "CURRENT_TIMESTAMP"
        valid = conn.execute(
            f"""SELECT id FROM agent_tasks WHERE id = ? AND user_id = ?
                AND status = 'running' AND lease_owner = ? AND lease_expires_at >= {clock}""",
            (task_id, user_id, worker_id),
        ).fetchone()
        run = conn.execute(
            """SELECT id FROM agent_review_runs WHERE id = ? AND task_id = ?
               AND user_id = ? AND worker_id = ? AND status = 'running'""",
            (review_run_id, task_id, user_id, worker_id),
        ).fetchone()
        if not valid or not run:
            return False
        conn.execute(
            """INSERT INTO agent_review_checkpoints
               (review_run_id, task_id, user_id, sequence, agent_id, role, status,
                provider, model, input_sha256, output_text, metadata_json)
               VALUES (?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?, ?, ?)
               ON CONFLICT (review_run_id, sequence) DO NOTHING""",
            (review_run_id, task_id, user_id, sequence, agent_id, role, provider,
             model, digest, output_text, _json(metadata)),
        )
        stored = conn.execute(
            """SELECT agent_id, role, provider, model, input_sha256, output_text, metadata_json
               FROM agent_review_checkpoints WHERE review_run_id = ? AND sequence = ?""",
            (review_run_id, sequence),
        ).fetchone()
        if not stored:
            return False
        expected_metadata = _json(metadata)
        if (stored["agent_id"] != agent_id or stored["role"] != role
                or stored["provider"] != provider or stored["model"] != model
                or stored["input_sha256"] != digest or stored["output_text"] != output_text
                or stored["metadata_json"] != expected_metadata):
            raise ValueError("Checkpoint sequence already contains a different result")
        return True


def set_review_run_status(
    review_run_id: str, worker_id: str, status: str, error_code: str | None = None,
) -> bool:
    if status not in {"completed", "failed", "interrupted"}:
        raise ValueError("Invalid review run status")
    with get_connection() as conn:
        cursor = conn.execute(
            """UPDATE agent_review_runs SET status = ?, error_code = ?,
               updated_at = CURRENT_TIMESTAMP, completed_at = CURRENT_TIMESTAMP
               WHERE id = ? AND worker_id = ? AND status = 'running'""",
            (status, (error_code or "")[:80] or None, review_run_id, worker_id),
        )
        return cursor.rowcount == 1


def list_review_runs(user_id: int, task_id: str) -> list[dict] | None:
    with get_connection() as conn:
        owned = conn.execute(
            "SELECT id FROM agent_tasks WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        ).fetchone()
        if not owned:
            return None
        runs = conn.execute(
            """SELECT id, attempt_number, workflow_version, status, error_code,
               created_at, updated_at, completed_at FROM agent_review_runs
               WHERE task_id = ? AND user_id = ? ORDER BY attempt_number""",
            (task_id, user_id),
        ).fetchall()
        result = []
        for run in runs:
            rows = conn.execute(
                """SELECT sequence, agent_id, role, status, provider, model,
                   input_sha256, output_text, metadata_json, created_at
                   FROM agent_review_checkpoints
                   WHERE review_run_id = ? AND user_id = ? ORDER BY sequence""",
                (run["id"], user_id),
            ).fetchall()
            checkpoint_items = [
                {**dict(row), "metadata": json.loads(row["metadata_json"] or "{}")}
                for row in rows
            ]
            decisions = conn.execute(
                """SELECT id, decision, rationale, created_at FROM agent_review_decisions
                   WHERE review_run_id = ? AND user_id = ? ORDER BY id ASC""",
                (run["id"], user_id),
            ).fetchall()
            decision_items = [
                {**dict(item), "decision_scope": "review_workflow_only_not_scientific_validation"}
                for item in decisions
            ]
            result.append({
                **dict(run),
                "checkpoints": checkpoint_items,
                "arbitration": _arbitration_packet(checkpoint_items),
                "decisions": decision_items,
                "current_decision": decision_items[-1] if decision_items else None,
            })
    return result


def _arbitration_packet(checkpoints: list[dict]) -> dict:
    by_role = {item["role"]: item for item in checkpoints}
    methodological = by_role.get("methodological_reviewer")
    adversarial = by_role.get("adversarial_reviewer")
    missing = [
        role for role, item in (
            ("methodological_reviewer", methodological),
            ("adversarial_reviewer", adversarial),
        ) if item is None
    ]
    if missing:
        status = "incomplete"
        model_relationship = "not_assessable"
    else:
        status = "ready_for_human_review"
        provider_metadata_complete = bool(
            methodological.get("provider") and adversarial.get("provider")
            and methodological.get("model") and adversarial.get("model")
        )
        same_provider = methodological.get("provider") == adversarial.get("provider")
        same_model = methodological.get("model") == adversarial.get("model")
        model_relationship = (
            "provider_model_metadata_incomplete"
            if not provider_metadata_complete
            else (
                "same_provider_and_model_role_separation_only"
                if same_provider and same_model
                else "provider_or_model_diversity_recorded_not_independence_proof"
            )
        )
    return {
        "status": status,
        "review_roles_present": [
            role for role, item in (
                ("methodological_reviewer", methodological),
                ("adversarial_reviewer", adversarial),
            ) if item is not None
        ],
        "missing_roles": missing,
        "model_relationship": model_relationship,
        "semantic_agreement": "not_assessed",
        "conflict_resolution": "unresolved_pending_human_review",
        "scientific_truth_assessment": "not_performed",
        "limitations": [
            "هذه طبقة تحكيم بنيوية تتحقق من اكتمال المراجعات ومصدرها، ولا تستنتج الاتفاق الدلالي من النصوص.",
            "اختلاف الدور أو النموذج لا يثبت الاستقلال المعرفي ولا صحة الادعاء.",
            "لا يغيّر هذا التقرير حالة الادعاء أو علاقة الدليل أو جودة المصدر.",
        ],
    }


def create_review_decision(
    user_id: int, task_id: str, review_run_id: str,
    decision: str, rationale: str,
) -> dict | None:
    allowed = {"approve", "reject", "request_revision"}
    rationale = (rationale or "").strip()
    if decision not in allowed:
        raise ValueError("Decision must be approve, reject, or request_revision")
    if len(rationale) < 20 or len(rationale) > 4000:
        raise ValueError("Decision rationale must contain 20–4000 characters")
    with get_connection() as conn:
        run = conn.execute(
            """SELECT id, status FROM agent_review_runs
               WHERE id = ? AND task_id = ? AND user_id = ?""",
            (review_run_id, task_id, user_id),
        ).fetchone()
        if not run:
            return None
        if run["status"] != "completed":
            raise ValueError("Only completed review runs can receive a human decision")
        checkpoint_rows = conn.execute(
            """SELECT role, provider, model FROM agent_review_checkpoints
               WHERE review_run_id = ? AND user_id = ?""",
            (review_run_id, user_id),
        ).fetchall()
        packet = _arbitration_packet([dict(row) for row in checkpoint_rows])
        if packet["status"] != "ready_for_human_review":
            raise ValueError("Both reviewer checkpoints are required before human review")
        inserted = conn.execute(
            """INSERT INTO agent_review_decisions
               (review_run_id, task_id, user_id, decision, rationale)
               VALUES (?, ?, ?, ?, ?) RETURNING id""",
            (review_run_id, task_id, user_id, decision, rationale),
        ).fetchone()
        decision_id = inserted["id"] if inserted else None
        stored = conn.execute(
            """SELECT id, decision, rationale, created_at FROM agent_review_decisions
               WHERE id = ? AND review_run_id = ? AND user_id = ?""",
            (decision_id, review_run_id, user_id),
        ).fetchone()
        return (
            {**dict(stored), "decision_scope": "review_workflow_only_not_scientific_validation"}
            if stored else None
        )


def list_review_decisions(user_id: int, review_run_id: str) -> list[dict] | None:
    with get_connection() as conn:
        owned = conn.execute(
            """SELECT id FROM agent_review_runs WHERE id = ? AND user_id = ?""",
            (review_run_id, user_id),
        ).fetchone()
        if not owned:
            return None
        rows = conn.execute(
            """SELECT id, decision, rationale, created_at FROM agent_review_decisions
               WHERE review_run_id = ? AND user_id = ? ORDER BY id ASC""",
            (review_run_id, user_id),
        ).fetchall()
    return [
        {**dict(row), "decision_scope": "review_workflow_only_not_scientific_validation"}
        for row in rows
    ]
