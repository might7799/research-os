import asyncio
import uuid

from fastapi.testclient import TestClient
import pytest

from app import agent_platform
from app.agent_reviews import create_review_decision, list_review_runs
from app.collaboration_room import build_collaboration_room
from app.providers.base import GenerationResult
from app.request_limits import SensitiveRouteRateLimitMiddleware
from app.worker import run_worker
from app.main import app

client = TestClient(app)


def register_user(prefix):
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
    return {"Authorization": f"Bearer {response.json()['token']}"}


class FakeProvider:
    """Deterministic provider double: no network access and no model billing."""

    def __init__(self, stop_event=None):
        self.calls = []
        self.stop_event = stop_event

    async def generate(self, prompt, system_instruction, max_output_tokens=1200):
        self.calls.append({
            "prompt": prompt,
            "system_instruction": system_instruction,
            "max_output_tokens": max_output_tokens,
        })
        role = "methodological" if "المراجع المنهجي" in system_instruction else (
            "adversarial" if "المراجع النقدي المضاد" in system_instruction else "synthesis"
        )
        if self.stop_event is not None and len(self.calls) == 3:
            self.stop_event.set()
        return GenerationResult(
            text=f"FAKE-{role}: نتيجة اختبارية لا تمثل حكماً علمياً.",
            provider="fake-provider",
            model="deterministic-test-model",
            input_tokens=10,
            output_tokens=12,
            total_tokens=22,
        )


def test_collaboration_handoff_retry_reuses_child_and_does_not_duplicate_feed_event():
    owner = register_user("handoff_retry")
    parent = client.post(
        "/api/agent-tasks",
        headers=owner,
        json={
            "agent_id": "research_orchestrator",
            "task_type": "general_research",
            "objective": "اختبر منع تكرار التسليم بعد انقطاع الاتصال.",
        },
    )
    assert parent.status_code == 202
    task_id = parent.json()["id"]
    payload = {
        "objective": "تحقق من التفسير البديل نفسه.",
        "idempotency_key": "stable-handoff-retry-key",
    }
    missing_key = client.post(
        f"/api/agent-tasks/{task_id}/handoff",
        headers=owner,
        json={"objective": payload["objective"]},
    )
    assert missing_key.status_code == 422

    first = client.post(f"/api/agent-tasks/{task_id}/handoff", headers=owner, json=payload)
    retry = client.post(f"/api/agent-tasks/{task_id}/handoff", headers=owner, json=payload)

    assert first.status_code == retry.status_code == 202
    assert first.json()["task"]["id"] == retry.json()["task"]["id"]
    room = client.get(f"/api/agent-tasks/{task_id}/collaboration", headers=owner)
    handoffs = [item for item in room.json()["feed"] if item["kind"] == "handoff"]
    assert len(handoffs) == 1
    assert handoffs[0]["metadata"]["child_task_id"] == first.json()["task"]["id"]

    client.post(f"/api/agent-tasks/{first.json()['task']['id']}/cancel", headers=owner)
    client.post(f"/api/agent-tasks/{task_id}/cancel", headers=owner)


def test_worker_fake_provider_completes_three_role_review_and_human_decision():
    owner = register_user("fake_collaboration")
    created = client.post(
        "/api/agent-tasks",
        headers=owner,
        json={
            "agent_id": "research_orchestrator",
            "task_type": "evidence_assessment",
            "objective": "اختبر دورة المراجعة والتوثيق باستخدام مزود وهمي فقط.",
            "context": {"claim": "ادعاء اختباري لا يمثل حقيقة علمية."},
            "idempotency_key": f"fake-e2e-{uuid.uuid4().hex}",
        },
    )
    assert created.status_code == 202
    # The shared test database may contain older queued tasks from other tests.
    # Give this isolated fixture first claim priority without consuming theirs.
    with agent_platform.get_connection() as conn:
        conn.execute(
            "UPDATE agent_tasks SET priority = 2147483647 WHERE id = ?",
            (created.json()["id"],),
        )
    stop_event = asyncio.Event()
    provider = FakeProvider(stop_event=stop_event)
    # Exercise the real worker poll/claim/lease/process loop, not just the
    # lower-level processor. The fake provider stops the loop after three calls.
    asyncio.run(run_worker(
        stop_event=stop_event,
        provider=provider,
        worker_id=f"fake-e2e-worker-{uuid.uuid4().hex[:8]}",
    ))
    assert len(provider.calls) == 3

    task_id = created.json()["id"]
    stored_task = client.get(f"/api/agent-tasks/{task_id}", headers=owner)
    assert stored_task.status_code == 200
    assert stored_task.json()["status"] == "succeeded"
    assert stored_task.json()["result"]["collaboration"]["provider_count"] == 1

    review_runs = list_review_runs(stored_task.json()["user_id"], task_id)
    assert len(review_runs) == 1
    review = review_runs[0]
    assert review["status"] == "completed"
    assert [item["role"] for item in review["checkpoints"]] == [
        "methodological_reviewer", "adversarial_reviewer", "research_orchestrator"
    ]
    assert review["arbitration"]["status"] == "ready_for_human_review"
    assert review["arbitration"]["semantic_agreement"] == "not_assessed"
    assert review["arbitration"]["scientific_truth_assessment"] == "not_performed"

    decision = create_review_decision(
        stored_task.json()["user_id"], task_id, review["id"], "request_revision",
        "قرار اختباري: يلزم إرفاق مصدر أولي قبل اعتماد أي استنتاج.",
    )
    assert decision["decision_scope"] == "review_workflow_only_not_scientific_validation"

    events = agent_platform.list_task_events(stored_task.json()["user_id"], task_id)
    room = build_collaboration_room(
        stored_task.json(),
        events,
        list_review_runs(stored_task.json()["user_id"], task_id),
    )
    assert any(item["kind"] == "review_checkpoint" for item in room["feed"])
    assert room["review_runs"][0]["current_decision"]["decision"] == "request_revision"


def test_collaboration_routes_have_explicit_rate_limit_rules():
    rules = SensitiveRouteRateLimitMiddleware._RULES
    messages = next(rule for rule in rules if rule[0].fullmatch(
        "/api/agent-tasks/123e4567-e89b-12d3-a456-426614174000/messages"
    ))
    handoff = next(rule for rule in rules if rule[0].fullmatch(
        "/api/agent-tasks/123e4567-e89b-12d3-a456-426614174000/handoff"
    ))
    assert messages[1:] == (30, 600)
    assert handoff[1:] == (10, 600)


def test_worker_still_requires_provider_credentials_in_production_mode(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY is required"):
        asyncio.run(run_worker(stop_event=asyncio.Event()))
