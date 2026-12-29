import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from fastapi.testclient import TestClient

from app import agent_platform
from app.main import app

client = TestClient(app)


def register_user(prefix="agent"):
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


def test_agent_directory_requires_auth_and_lists_seeded_roles():
    assert client.get("/api/agents").status_code == 403
    headers = register_user()
    response = client.get("/api/agents", headers=headers)
    assert response.status_code == 200
    assert {item["id"] for item in response.json()} >= {
        "research_orchestrator",
        "methodological_reviewer",
        "adversarial_reviewer",
    }


def test_task_creation_idempotency_and_tenant_isolation():
    owner = register_user("agent_owner")
    other = register_user("agent_other")
    payload = {
        "agent_id": "methodological_reviewer",
        "task_type": "research_design",
        "objective": "افحص صلاحية تصميم التجربة العنقودية.",
        "context": {"study": "pilot", "cluster_count": 12},
        "idempotency_key": "design-review-v1",
    }
    first = client.post("/api/agent-tasks", headers=owner, json=payload)
    assert first.status_code == 202
    task = first.json()
    assert task["status"] == "queued"
    assert task["context"]["cluster_count"] == 12
    assert task["attempt_count"] == 0

    repeated = client.post("/api/agent-tasks", headers=owner, json=payload)
    assert repeated.status_code == 202
    assert repeated.json()["id"] == task["id"]

    conflict = dict(payload, objective="هدف مختلف")
    assert client.post("/api/agent-tasks", headers=owner, json=conflict).status_code == 409

    assert client.get(f"/api/agent-tasks/{task['id']}", headers=other).status_code == 404
    assert client.get("/api/agent-tasks", headers=other).json() == []
    assert client.get("/api/agent-tasks?status=unknown", headers=owner).status_code == 422
    assert client.post(f"/api/agent-tasks/{task['id']}/cancel", headers=owner).json()["status"] == "cancelled"


def test_worker_lease_retry_and_completion_are_auditable():
    headers = register_user("agent_worker")
    created = client.post(
        "/api/agent-tasks",
        headers=headers,
        json={
            "agent_id": "adversarial_reviewer",
            "task_type": "evidence_assessment",
            "objective": "ابحث عن أقوى تفسير بديل للادعاء.",
        },
    )
    assert created.status_code == 202
    task_id = created.json()["id"]

    claimed = agent_platform.claim_next_task("worker-A", lease_seconds=45)
    assert claimed["id"] == task_id
    assert claimed["status"] == "running"
    assert claimed["attempt_count"] == 1
    assert agent_platform.heartbeat_task(task_id, "worker-A", 45) is True
    assert agent_platform.heartbeat_task(task_id, "worker-B", 45) is False

    assert agent_platform.fail_task(task_id, "worker-A", "provider_timeout", retryable=True) is True
    retried = agent_platform.claim_next_task("worker-B", lease_seconds=45)
    assert retried["id"] == task_id
    assert retried["attempt_count"] == 2
    assert agent_platform.finish_task(
        task_id, "worker-B", {"critique": "توجد فرضية بديلة تحتاج اختباراً."}
    ) is True
    assert agent_platform.finish_task(task_id, "worker-B", {"critique": "duplicate"}) is False

    final = client.get(f"/api/agent-tasks/{task_id}", headers=headers)
    assert final.status_code == 200
    assert final.json()["status"] == "succeeded"
    assert final.json()["result"]["critique"].startswith("توجد فرضية")
    history = client.get(f"/api/agent-tasks/{task_id}/events", headers=headers)
    assert history.status_code == 200
    assert [event["event_type"] for event in history.json()] == [
        "created", "claimed", "retry_scheduled", "claimed", "succeeded"
    ]
    assert "worker_id" not in history.json()[1]["metadata"]
    with agent_platform.get_connection() as conn:
        events = conn.execute(
            "SELECT event_type FROM agent_task_events WHERE task_id = ? ORDER BY id",
            (task_id,),
        ).fetchall()
    assert [row["event_type"] for row in events] == [
        "created", "claimed", "retry_scheduled", "claimed", "succeeded"
    ]


def test_cancel_queued_task_and_worker_cannot_claim_it():
    headers = register_user("agent_cancel")
    created = client.post(
        "/api/agent-tasks",
        headers=headers,
        json={"objective": "مهمة يجب إلغاؤها قبل التنفيذ."},
    )
    task_id = created.json()["id"]
    cancelled = client.post(f"/api/agent-tasks/{task_id}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert agent_platform.claim_next_task("worker-cancel-test") is None


def test_expired_worker_lease_is_requeued_and_audited():
    headers = register_user("agent_lease")
    created = client.post(
        "/api/agent-tasks",
        headers=headers,
        json={"objective": "اختبر استعادة المهمة بعد توقف العامل."},
    )
    task_id = created.json()["id"]
    claimed = agent_platform.claim_next_task("worker-crashed", lease_seconds=30)
    assert claimed["id"] == task_id

    with agent_platform.get_connection() as conn:
        conn.execute(
            "UPDATE agent_tasks SET lease_expires_at = '2000-01-01 00:00:00' WHERE id = ?",
            (task_id,),
        )

    # A worker whose lease has expired must not revive or complete the task,
    # even if no replacement worker has claimed it yet.
    assert agent_platform.heartbeat_task(task_id, "worker-crashed", 30) is False
    assert agent_platform.finish_task(task_id, "worker-crashed", {"late": True}) is False
    assert agent_platform.fail_task(task_id, "worker-crashed", "late_failure") is False

    recovered = agent_platform.claim_next_task("worker-recovery", lease_seconds=30)
    assert recovered["id"] == task_id
    assert recovered["attempt_count"] == 2
    with agent_platform.get_connection() as conn:
        events = conn.execute(
            "SELECT event_type, from_status, to_status FROM agent_task_events WHERE task_id = ? ORDER BY id",
            (task_id,),
        ).fetchall()
    assert [(row["event_type"], row["from_status"], row["to_status"]) for row in events] == [
        ("created", None, "queued"),
        ("claimed", "queued", "running"),
        ("lease_expired", "running", "queued"),
        ("claimed", "queued", "running"),
    ]



def test_task_type_allowlist_rejects_unregistered_work_before_queueing():
    headers = register_user("agent_allowlist")
    response = client.post(
        "/api/agent-tasks",
        headers=headers,
        json={
            "agent_id": "research_orchestrator",
            "task_type": "arbitrary_external_action",
            "objective": "يجب رفض هذا النوع قبل دخوله الطابور.",
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Unsupported task type"


def test_generation_budget_reservation_is_atomic_and_auditable():
    headers = register_user("agent_budget")
    created = client.post(
        "/api/agent-tasks",
        headers=headers,
        json={
            "agent_id": "research_orchestrator",
            "task_type": "research_design",
            "objective": "اختبر الحد الصارم لاستدعاءات النموذج.",
        },
    )
    assert created.status_code == 202
    task_id = created.json()["id"]
    claimed = agent_platform.claim_next_task("budget-worker", lease_seconds=60)
    assert claimed["id"] == task_id

    with agent_platform.get_connection() as conn:
        conn.execute("UPDATE agent_tasks SET budget_units = 1 WHERE id = ?", (task_id,))

    first = agent_platform.reserve_task_budget_unit(task_id, "budget-worker")
    second = agent_platform.reserve_task_budget_unit(task_id, "budget-worker")
    assert first == {"reserved": True, "used": 1, "limit": 1}
    assert second == {
        "reserved": False, "reason": "budget_exhausted", "used": 1, "limit": 1,
    }

    task = client.get(f"/api/agent-tasks/{task_id}", headers=headers).json()
    assert task["budget_units"] == 1
    assert task["budget_units_used"] == 1
    events = client.get(f"/api/agent-tasks/{task_id}/events", headers=headers).json()
    assert [event["event_type"] for event in events][-1] == "budget_unit_reserved"



def test_worker_claim_filter_leaves_legacy_unsupported_tasks_queued():
    suffix = uuid.uuid4().hex[:10]
    registered = client.post(
        "/api/auth/register",
        json={
            "username": f"legacy_{suffix}",
            "email": f"{suffix}@example.com",
            "password": "StrongPass123!",
        },
    )
    assert registered.status_code == 201
    headers = {"Authorization": f"Bearer {registered.json()['token']}"}
    with agent_platform.get_connection() as conn:
        owner = conn.execute("SELECT id FROM users WHERE email = ?", (f"{suffix}@example.com",)).fetchone()
        conn.execute(
            """INSERT INTO agent_tasks
               (id, user_id, agent_id, task_type, objective, context_json, status,
                priority, attempt_count, max_attempts, budget_units, budget_units_used)
               VALUES (?, ?, 'research_orchestrator', 'legacy_unregistered', ?, '{}',
                       'queued', 0, 0, 3, 10, 0)""",
            (str(uuid.uuid4()), owner["id"], "مهمة قديمة غير مدعومة"),
        )
        legacy_id = conn.execute(
            "SELECT id FROM agent_tasks WHERE user_id = ? AND task_type = 'legacy_unregistered'",
            (owner["id"],),
        ).fetchone()["id"]

    created = client.post(
        "/api/agent-tasks",
        headers=headers,
        json={
            "agent_id": "research_orchestrator",
            "task_type": "research_design",
            "objective": "مهمة مسموح بها.",
        },
    )
    assert created.status_code == 202
    claimed = agent_platform.claim_next_task(
        "allowlist-worker", lease_seconds=60,
        task_types=tuple(agent_platform.SUPPORTED_TASK_TYPES),
    )
    assert claimed["id"] == created.json()["id"]

    legacy = client.get(f"/api/agent-tasks/{legacy_id}", headers=headers)
    assert legacy.status_code == 200
    assert legacy.json()["status"] == "queued"


def test_collaboration_room_exposes_auditable_timeline_and_limits():
    owner = register_user("room_owner")
    other = register_user("room_other")
    created = client.post(
        "/api/agent-tasks",
        headers=owner,
        json={
            "agent_id": "research_orchestrator",
            "task_type": "evidence_assessment",
            "objective": "افحص قوة الدليل وحدود الاستنتاج دون افتراض صحة الادعاء.",
            "context": {"claim_id": 17},
        },
    )
    assert created.status_code == 202
    task_id = created.json()["id"]

    room = client.get(f"/api/agent-tasks/{task_id}/collaboration", headers=owner)
    assert room.status_code == 200
    payload = room.json()
    assert payload["room_scope"] == "auditable_task_review_timeline_not_realtime_group_chat"
    assert {item["id"] for item in payload["participants"]} >= {
        "user", "research_orchestrator", "methodological_reviewer",
        "adversarial_reviewer", "system",
    }
    assert any(
        item["kind"] == "task" and item["actor"] == "user"
        and "قوة الدليل" in item["content"]
        for item in payload["feed"]
    )
    assert payload["collaboration_limits"]["independent_model_corroboration"] is False
    assert payload["collaboration_limits"]["semantic_agreement"] == "not_assessed"
    assert payload["collaboration_limits"]["scientific_truth_assessment"] == "not_performed"

    hidden = client.get(f"/api/agent-tasks/{task_id}/collaboration", headers=other)
    assert hidden.status_code == 404
    cancelled = client.post(f"/api/agent-tasks/{task_id}/cancel", headers=owner)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"


def test_collaboration_room_requires_authentication_and_hides_unknown_tasks():
    assert client.get("/api/agent-tasks/not-a-task/collaboration").status_code == 403
    headers = register_user("room_missing")
    missing = client.get(
        "/api/agent-tasks/not-a-task/collaboration", headers=headers
    )
    assert missing.status_code == 404


def test_collaboration_messages_are_durable_and_handoffs_create_linked_queued_tasks():
    owner = register_user("collaboration_writer")
    other = register_user("collaboration_reader")
    created = client.post(
        "/api/agent-tasks",
        headers=owner,
        json={
            "agent_id": "research_orchestrator",
            "task_type": "evidence_assessment",
            "objective": "قيّم حدود الدليل قبل بناء الاستنتاج.",
            "context": {"claim_id": 31},
        },
    )
    assert created.status_code == 202
    parent_id = created.json()["id"]

    saved = client.post(
        f"/api/agent-tasks/{parent_id}/messages",
        headers=owner,
        json={"content": "يرجى فصل ما تثبته الدراسة عما لا تسمح بياناتها باستنتاجه."},
    )
    assert saved.status_code == 201
    assert saved.json()["metadata"]["actor"] == "user"

    hidden_message = client.post(
        f"/api/agent-tasks/{parent_id}/messages",
        headers=other,
        json={"content": "رسالة لا يحق لهذا المستخدم إضافتها."},
    )
    assert hidden_message.status_code == 404

    handoff = client.post(
        f"/api/agent-tasks/{parent_id}/handoff",
        headers=owner,
        json={
            "objective": "افحص التفسيرات البديلة وحدد ما يحتاج إلى مصدر إضافي.",
            "idempotency_key": "follow-up-collaboration-31",
        },
    )
    assert handoff.status_code == 202
    child = handoff.json()["task"]
    assert child["status"] == "queued"
    assert child["context"]["parent_task_id"] == parent_id
    assert handoff.json()["handoff_status"] == "queued_not_executed"
    assert handoff.json()["worker_execution"] == "not_confirmed"

    room = client.get(
        f"/api/agent-tasks/{parent_id}/collaboration", headers=owner
    )
    assert room.status_code == 200
    kinds = [entry["kind"] for entry in room.json()["feed"]]
    assert "message" in kinds
    assert "handoff" in kinds
    handoff_entry = next(entry for entry in room.json()["feed"] if entry["kind"] == "handoff")
    assert handoff_entry["metadata"]["child_task_id"] == child["id"]

    foreign_room = client.get(
        f"/api/agent-tasks/{parent_id}/collaboration", headers=other
    )
    assert foreign_room.status_code == 404
    assert client.post(
        f"/api/agent-tasks/{child['id']}/cancel", headers=owner
    ).json()["status"] == "cancelled"
    assert client.post(
        f"/api/agent-tasks/{parent_id}/cancel", headers=owner
    ).json()["status"] == "cancelled"


def test_collaboration_message_rejects_blank_and_oversized_content():
    owner = register_user("collaboration_limits")
    created = client.post(
        "/api/agent-tasks",
        headers=owner,
        json={
            "agent_id": "research_orchestrator",
            "task_type": "general_research",
            "objective": "اختبر حدود الرسائل.",
            "context": {},
        },
    )
    task_id = created.json()["id"]
    blank = client.post(
        f"/api/agent-tasks/{task_id}/messages", headers=owner,
        json={"content": "   "},
    )
    assert blank.status_code == 422
    oversized = client.post(
        f"/api/agent-tasks/{task_id}/messages", headers=owner,
        json={"content": "x" * 6001},
    )
    assert oversized.status_code == 422
    assert client.post(
        f"/api/agent-tasks/{task_id}/cancel", headers=owner
    ).json()["status"] == "cancelled"


def test_external_agent_response_is_manual_unverified_and_tenant_scoped():
    owner = register_user("external_agent_import_owner")
    other = register_user("external_agent_import_other")
    created = client.post(
        "/api/agent-tasks",
        headers=owner,
        json={
            "agent_id": "research_orchestrator",
            "task_type": "evidence_assessment",
            "objective": "راجع أثر التدخل مع وكيل خارجي.",
            "context": {},
        },
    )
    assert created.status_code == 202
    task_id = created.json()["id"]

    payload = {
        "provider": "Gemini",
        "agent_name": "مراجع خارجي",
        "model": "model-label-entered-by-researcher",
        "role": "adversarial_review",
        "content": "لم أجد في المقتطف ما يثبت التعميم خارج العينة.",
        "sources": [
            "https://example.org/research-paper",
            "DOI: 10.1234/example.2026",
        ],
    }
    unauthenticated = client.post(
        f"/api/agent-tasks/{task_id}/external-responses",
        json=payload,
    )
    assert unauthenticated.status_code == 403

    imported = client.post(
        f"/api/agent-tasks/{task_id}/external-responses",
        headers=owner,
        json=payload,
    )
    assert imported.status_code == 201
    assert imported.json()["provider_api_called"] is False
    assert imported.json()["identity_status"] == "user_declared_unverified"

    room = client.get(
        f"/api/agent-tasks/{task_id}/collaboration",
        headers=owner,
    )
    assert room.status_code == 200
    response = next(
        item for item in room.json()["feed"]
        if item["kind"] == "external_agent_response"
    )
    assert response["actor_label"] == "Gemini · مراجع خارجي"
    assert response["content"] == payload["content"]
    assert response["metadata"]["sources"] == payload["sources"]
    assert response["metadata"]["identity_status"] == "user_declared_unverified"
    assert response["metadata"]["content_trust"] == "untrusted_external_input"
    assert response["metadata"]["provider_api_called"] is False
    assert any(
        item["kind"] == "external_agent"
        and item["label"] == "Gemini · مراجع خارجي"
        for item in room.json()["participants"]
    )
    assert room.json()["collaboration_limits"]["external_agent_mode"] == "manual_import_only"
    assert room.json()["collaboration_limits"]["external_agent_content_is_untrusted"] is True

    hidden = client.post(
        f"/api/agent-tasks/{task_id}/external-responses",
        headers=other,
        json=payload,
    )
    assert hidden.status_code == 404
    assert client.post(
        f"/api/agent-tasks/{task_id}/cancel",
        headers=owner,
    ).json()["status"] == "cancelled"


def test_external_agent_response_import_rejects_invalid_or_oversized_input():
    owner = register_user("external_agent_import_limits")
    created = client.post(
        "/api/agent-tasks",
        headers=owner,
        json={
            "agent_id": "research_orchestrator",
            "task_type": "general_research",
            "objective": "اختبر حدود استيراد الوكيل الخارجي.",
            "context": {},
        },
    )
    task_id = created.json()["id"]
    endpoint = f"/api/agent-tasks/{task_id}/external-responses"
    valid = {
        "provider": "Claude",
        "agent_name": "External reviewer",
        "role": "research",
        "content": "A bounded test response.",
    }

    blank = client.post(endpoint, headers=owner, json={**valid, "content": "   "})
    assert blank.status_code == 422
    oversized = client.post(endpoint, headers=owner, json={**valid, "content": "x" * 12001})
    assert oversized.status_code == 422
    too_many_sources = client.post(
        endpoint, headers=owner, json={**valid, "sources": [f"source-{i}" for i in range(21)]}
    )
    assert too_many_sources.status_code == 422
    invalid_role = client.post(endpoint, headers=owner, json={**valid, "role": "system_admin"})
    assert invalid_role.status_code == 422
    assert client.post(
        f"/api/agent-tasks/{task_id}/cancel", headers=owner
    ).json()["status"] == "cancelled"


def test_concurrent_task_retries_share_one_idempotent_task_in_postgres():
    with agent_platform.get_connection() as conn:
        if not getattr(conn, "is_postgresql", False):
            pytest.skip("PostgreSQL row-lock concurrency behavior")
    headers = register_user("agent_concurrent_retry")
    payload = {
        "agent_id": "research_orchestrator",
        "task_type": "general_research",
        "objective": "تحقق من منع إنشاء مهمتين عند إعادة الطلب بالتزامن.",
        "context": {"source": "concurrency-regression"},
        "idempotency_key": f"concurrent-{uuid.uuid4().hex}",
    }
    barrier = Barrier(2)

    def submit_same_request():
        barrier.wait(timeout=5)
        return client.post("/api/agent-tasks", headers=headers, json=payload)

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: submit_same_request(), range(2)))

    assert [response.status_code for response in responses] == [202, 202]
    assert responses[0].json()["id"] == responses[1].json()["id"]
    client.post(
        f"/api/agent-tasks/{responses[0].json()['id']}/cancel",
        headers=headers,
    )
