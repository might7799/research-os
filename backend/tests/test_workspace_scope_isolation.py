import uuid

from fastapi.testclient import TestClient

from app.main import app
from app.database import get_connection


client = TestClient(app)


def _register(prefix):
    suffix = uuid.uuid4().hex[:10]
    response = client.post(
        "/api/auth/register",
        json={
            "username": f"{prefix}_{suffix}",
            "email": f"{suffix}@example.com",
            "password": "StrongPass123!",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _workspace(headers, title):
    response = client.post(
        "/api/workspaces",
        headers=headers,
        json={"title": title, "research_question": f"Isolation test: {title}"},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _claim(headers, title, workspace_id):
    response = client.post(
        "/api/claims",
        headers=headers,
        json={"claim_text": title, "status": "draft", "workspace_id": workspace_id},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _evidence(headers, title, workspace_id):
    response = client.post(
        "/api/evidence",
        headers=headers,
        json={
            "source_id": f"source:{uuid.uuid4().hex}",
            "source_title": title,
            "excerpt": f"Private excerpt for {title}",
            "evidence_type": "abstract",
            "relation": "supporting",
            "workspace_id": workspace_id,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_cross_workspace_evidence_and_claim_relations_are_rejected():
    owner = _register("scope_pair")
    headers = {"Authorization": f"Bearer {owner['token']}"}
    workspace_a = _workspace(headers, "Workspace A")
    workspace_b = _workspace(headers, "Workspace B")
    claim_a = _claim(headers, "Claim in A", workspace_a)
    claim_b = _claim(headers, "Claim in B", workspace_b)
    evidence_b = _evidence(headers, "Evidence in B", workspace_b)

    evidence_link = client.post(
        f"/api/claims/{claim_a}/evidence",
        headers=headers,
        json={"evidence_id": evidence_b},
    )
    relation_link = client.post(
        f"/api/claims/{claim_a}/relations",
        headers=headers,
        json={"target_claim_id": claim_b, "relation": "supports"},
    )

    assert evidence_link.status_code == 409
    assert relation_link.status_code == 409
    with get_connection() as conn:
        assert conn.execute(
            "SELECT 1 FROM claim_evidence WHERE claim_id = ? AND evidence_id = ?",
            (claim_a, evidence_b),
        ).fetchone() is None
        assert conn.execute(
            "SELECT 1 FROM claim_relations WHERE source_claim_id = ? AND target_claim_id = ?",
            (claim_a, claim_b),
        ).fetchone() is None


def test_legacy_cross_workspace_links_are_hidden_from_claim_and_workspace_reads():
    owner = _register("legacy_scope")
    headers = {"Authorization": f"Bearer {owner['token']}"}
    user_id = owner["user"]["id"]
    workspace_a = _workspace(headers, "Legacy A")
    workspace_b = _workspace(headers, "Legacy B")
    claim_a = _claim(headers, "Claim A", workspace_a)
    claim_b = _claim(headers, "Claim B", workspace_b)
    evidence_b = _evidence(headers, "Evidence B", workspace_b)

    # Simulate rows created before the workspace-scope guard existed.
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO claim_evidence (claim_id, evidence_id) VALUES (?, ?)",
            (claim_a, evidence_b),
        )
        conn.execute(
            """
            INSERT INTO claim_relations
                (user_id, source_claim_id, target_claim_id, relation, workspace_id)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, claim_a, claim_b, "supports", workspace_a),
        )

    claim_read = client.get(f"/api/claims/{claim_a}", headers=headers)
    relation_read = client.get(f"/api/claims/{claim_a}/relations", headers=headers)
    workspace_read = client.get(f"/api/workspaces/{workspace_a}/view", headers=headers)

    assert claim_read.status_code == 200
    assert claim_read.json()["evidence"] == []
    assert relation_read.status_code == 200
    assert relation_read.json() == []
    assert workspace_read.status_code == 200
    assert workspace_read.json()["evidence"] == []
    assert workspace_read.json()["summary"]["claim_relation_count"] == 0
    assert all(
        item["id"] != evidence_b
        for claim in workspace_read.json()["claims"]
        for item in claim.get("evidence", [])
    )
