import uuid

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def auth_headers():
    suffix = uuid.uuid4().hex[:10]
    response = client.post(
        "/api/auth/register",
        json={
            "username": f"eval_{suffix}",
            "email": f"{suffix}@example.com",
            "password": "StrongPass123!",
        },
    )
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['token']}"}


def test_evaluation_case_bank_requires_authentication():
    assert client.get("/api/evaluation/cases").status_code == 403


def test_authenticated_user_receives_versioned_case_bank():
    response = client.get("/api/evaluation/cases", headers=auth_headers())
    assert response.status_code == 200
    payload = response.json()
    assert payload["dataset_id"] == "research-os-siel-v1"
    assert payload["case_count"] == 60
    assert len(payload["cases"]) == 60
    assert len(payload["categories"]) == 6
    assert len(payload["fingerprint_sha256"]) == 64
