import uuid

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_evaluation_case_bank_requires_authentication():
    response = client.get("/api/evaluation/cases")
    assert response.status_code == 403


def test_evaluation_case_bank_is_versioned_and_complete():
    suffix = uuid.uuid4().hex[:10]
    registered = client.post(
        "/api/auth/register",
        json={
            "username": f"eval_{suffix}",
            "email": f"{suffix}@example.com",
            "password": "StrongPass123!",
        },
    )
    assert registered.status_code == 201
    headers = {"Authorization": f"Bearer {registered.json()['token']}"}

    response = client.get("/api/evaluation/cases", headers=headers)
    assert response.status_code == 200
    payload = response.json()
    assert payload["dataset_id"] == "research-os-siel-v1"
    assert payload["version"] == "1.0.0"
    assert payload["rubric_version"] == "1.1.0"
    assert payload["case_count"] == 60
    assert len(payload["fingerprint_sha256"]) == 64
    assert len(payload["categories"]) == 6
    assert len(payload["cases"]) == 60
    assert len(payload["scoring_rubric"]["dimensions"]) == 5
    assert all(len(item["levels"]) == 5 for item in payload["scoring_rubric"]["dimensions"])
    assert payload["cases"][0]["prompt"]
