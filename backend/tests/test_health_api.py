from fastapi.testclient import TestClient

from app.main import app


def test_health_endpoint_connects_to_postgres_and_redis():
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"
    assert body["redis"] == "connected"
    assert body["tms_mode"] == "mock"
    assert body["llm_mode"] == "mock"
    assert body["eval_api_enabled"] is False
