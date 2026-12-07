from fastapi.testclient import TestClient
import pytest

import main


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DB", str(tmp_path / "test_ultracare.db"))
    monkeypatch.setattr(main, "API_KEY", "test-secret")
    return TestClient(main.app)


def test_auth_required(client):
    payload = {
        "request_type": "service_request",
        "priority": "P2",
        "issue_summary": "Grinder motor humming but drum not rotating",
    }
    assert client.post("/api/v1/service-requests", json=payload).status_code == 401
    assert client.post(
        "/api/v1/service-requests",
        json=payload,
        headers={"x-api-key": "wrong"},
    ).status_code == 401
    assert client.get("/api/v1/service-requests/1").status_code == 401
    assert client.get("/api/v1/service-requests/1/status").status_code == 401
    assert client.patch(
        "/api/v1/service-requests/1/status",
        json={"status": "in_progress"},
    ).status_code == 401


def test_create_assigns_ascending_ticket_ids(client):
    headers = {"x-api-key": "test-secret"}
    payload = {
        "request_type": "service_request",
        "priority": "P1",
        "issue_summary": "Sparks noticed near power cord",
        "customer_name": "Asha",
        "mobile_number": "9876543210",
        "product_category": "wet_grinder",
        "safety_flag": True,
    }

    ids = []
    for _ in range(11):
        resp = client.post("/api/v1/service-requests", json=payload, headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert body["message"] == "Request stored"
        ids.append(body["ticket_id"])

    assert ids == [str(i) for i in range(1, 12)]

    get_resp = client.get("/api/v1/service-requests/1", headers=headers)
    assert get_resp.status_code == 200
    fetched = get_resp.json()
    assert fetched["ticket_id"] == "1"
    assert fetched["status"] == "open"
    assert fetched["created_at"]
    assert fetched["issue_summary"] == payload["issue_summary"]
    assert fetched["customer_name"] == "Asha"
    assert fetched["safety_flag"] is True


def test_status_lookup_and_update(client):
    headers = {"x-api-key": "test-secret"}
    payload = {
        "request_type": "service_request",
        "priority": "P3",
        "issue_summary": "Steam leaking around lid",
        "customer_name": "Ravi",
        "mobile_number": "9876543210",
        "full_address": "Coimbatore",
        "product_category": "pressure_cooker",
    }
    created = client.post("/api/v1/service-requests", json=payload, headers=headers)
    assert created.json()["ticket_id"] == "1"

    status_resp = client.get("/api/v1/service-requests/ 1 /status", headers=headers)
    assert status_resp.status_code == 200
    status_body = status_resp.json()
    assert status_body["success"] is True
    assert status_body["found"] is True
    assert status_body["ticket_id"] == "1"
    assert status_body["status"] == "open"
    assert status_body["status_message"] == main.STATUS_TEXT["open"]
    assert "customer_name" not in status_body
    assert "mobile_number" not in status_body
    assert "full_address" not in status_body

    patch_resp = client.patch(
        "/api/v1/service-requests/1/status",
        json={"status": "scheduled"},
        headers=headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json() == {"success": True, "ticket_id": "1", "status": "scheduled"}

    after_resp = client.get("/api/v1/service-requests/1/status", headers=headers)
    assert after_resp.json()["status"] == "scheduled"
    assert after_resp.json()["status_message"] == main.STATUS_TEXT["scheduled"]


def test_missing_ticket_responses(client):
    headers = {"x-api-key": "test-secret"}
    assert client.get("/api/v1/service-requests/999", headers=headers).status_code == 404
    assert client.patch(
        "/api/v1/service-requests/999/status",
        json={"status": "resolved"},
        headers=headers,
    ).status_code == 404

    missing_status = client.get("/api/v1/service-requests/999/status", headers=headers)
    assert missing_status.status_code == 200
    assert missing_status.json() == {
        "success": False,
        "found": False,
        "message": "No request found with this number.",
    }


def test_validation_errors(client):
    headers = {"x-api-key": "test-secret"}
    assert (
        client.post(
            "/api/v1/service-requests",
            json={"request_type": "invalid_type", "priority": "P1", "issue_summary": "Test"},
            headers=headers,
        ).status_code
        == 422
    )
    assert (
        client.patch(
            "/api/v1/service-requests/1/status",
            json={"status": "unknown_status"},
            headers=headers,
        ).status_code
        == 422
    )
