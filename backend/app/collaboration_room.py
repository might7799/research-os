"""Read model for a durable, auditable human-agent collaboration room.

This layer composes existing task, event, reviewer checkpoint, and decision records.
It does not create a second source of truth or imply semantic agreement.
"""
from __future__ import annotations

from typing import Any


def build_collaboration_room(
    task: dict[str, Any],
    events: list[dict[str, Any]],
    review_runs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a chronological room view from existing durable records."""
    feed: list[dict[str, Any]] = []

    feed.append({
        "kind": "task",
        "actor": "user",
        "actor_label": "الباحث",
        "content": task.get("objective", ""),
        "created_at": task.get("created_at"),
        "sequence": 0,
        "metadata": {
            "task_type": task.get("task_type"),
            "agent_id": task.get("agent_id"),
        },
    })

    for event in events:
        metadata = event.get("metadata") or {}
        event_type = event.get("event_type", "")
        if event_type == "collaboration_message":
            feed.append({
                "kind": "message",
                "actor": metadata.get("actor", "user"),
                "actor_label": metadata.get("actor_label", "الباحث"),
                "content": metadata.get("content", ""),
                "created_at": event.get("created_at"),
                "sequence": 0,
                "metadata": {"message_type": metadata.get("message_type", "human_message")},
            })
        elif event_type == "collaboration_handoff":
            feed.append({
                "kind": "handoff",
                "actor": metadata.get("actor", "user"),
                "actor_label": metadata.get("actor_label", "الباحث"),
                "content": metadata.get("objective", ""),
                "created_at": event.get("created_at"),
                "sequence": 0,
                "metadata": {
                    "child_task_id": metadata.get("child_task_id"),
                    "handoff_status": metadata.get("handoff_status", "queued_not_executed"),
                },
            })
        else:
            feed.append({
                "kind": "event",
                "actor": "system",
                "actor_label": "سجل النظام",
                "content": event_type,
                "created_at": event.get("created_at"),
                "sequence": 0,
                "metadata": {
                    "from_status": event.get("from_status"),
                    "to_status": event.get("to_status"),
                    **metadata,
                },
            })

    for run in review_runs:
        for checkpoint in run.get("checkpoints", []):
            role = checkpoint.get("role") or checkpoint.get("agent_id") or "agent"
            labels = {
                "methodological_reviewer": "سند · المراجع المنهجي",
                "adversarial_reviewer": "سند · المراجع النقدي",
                "research_orchestrator": "السراج · منسق البحث",
            }
            feed.append({
                "kind": "review_checkpoint",
                "actor": role,
                "actor_label": labels.get(role, role),
                "content": checkpoint.get("output_text", ""),
                "created_at": checkpoint.get("created_at"),
                "sequence": int(checkpoint.get("sequence") or 0),
                "metadata": {
                    "review_run_id": run.get("id"),
                    "attempt_number": run.get("attempt_number"),
                    "provider": checkpoint.get("provider"),
                    "model": checkpoint.get("model"),
                    "status": checkpoint.get("status"),
                    "input_sha256": checkpoint.get("input_sha256"),
                    **(checkpoint.get("metadata") or {}),
                },
            })
        for decision in run.get("decisions", []):
            feed.append({
                "kind": "human_decision",
                "actor": "user",
                "actor_label": "قرار الباحث",
                "content": decision.get("rationale", ""),
                "created_at": decision.get("created_at"),
                "sequence": 0,
                "metadata": {
                    "decision": decision.get("decision"),
                    "decision_scope": decision.get("decision_scope"),
                    "review_run_id": run.get("id"),
                },
            })

    # Stable ordering: timestamps first, then task/event/checkpoint sequence.
    feed.sort(key=lambda item: (
        str(item.get("created_at") or ""),
        item.get("sequence") or 0,
        {"task": 0, "event": 1, "review_checkpoint": 2, "human_decision": 3}.get(item["kind"], 9),
    ))

    checkpoints = [
        checkpoint
        for run in review_runs
        for checkpoint in run.get("checkpoints", [])
    ]
    models = {
        (item.get("provider"), item.get("model"))
        for item in checkpoints
        if item.get("provider") or item.get("model")
    }
    return {
        "task": task,
        "participants": [
            {"id": "user", "label": "الباحث", "kind": "human"},
            {"id": "research_orchestrator", "label": "السراج · منسق البحث", "kind": "agent"},
            {"id": "methodological_reviewer", "label": "سند · المراجع المنهجي", "kind": "agent"},
            {"id": "adversarial_reviewer", "label": "سند · المراجع النقدي", "kind": "agent"},
            {"id": "system", "label": "سجل النظام", "kind": "system"},
        ],
        "feed": feed,
        "review_runs": review_runs,
        "collaboration_limits": {
            "workflow": "sequential_role_review",
            "maximum_generation_calls_per_orchestrator_run": 3,
            "provider_model_pairs_observed": len(models),
            "independent_model_corroboration": False,
            "semantic_agreement": "not_assessed",
            "scientific_truth_assessment": "not_performed",
            "human_decision_changes_scientific_claims": False,
        },
        "room_scope": "auditable_task_review_timeline_not_realtime_group_chat",
    }
