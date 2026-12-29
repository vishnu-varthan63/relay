"""Integration and resilience tests for Relay."""

from fastapi.testclient import TestClient

from relay.app import create_app
from relay.config import Settings


def _make_client(tmp_path, max_requests: int = 100) -> TestClient:
    db_file = tmp_path / "test_relay.db"
    cfg = Settings(
        database_url=f"sqlite:///{db_file}",
        rate_limit_requests=max_requests,
        rate_limit_window_seconds=60,
    )
    return TestClient(create_app(cfg))


def test_health_and_runbooks_seeded(tmp_path):
    with _make_client(tmp_path) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["runbooks_indexed"] >= 4
        assert "X-Request-ID" in resp.headers


def test_idempotent_incident_triage_and_streaming(tmp_path):
    payload = {
        "source_system": "auv-telemetry-gw",
        "title": "IMU heading drift and sensor packet drop",
        "description": "Experiencing IMU drift with serial checksum mismatch and telemetry heartbeat gaps.",
        "telemetry": {"packet_drop_pct": 8.4, "depth_m": 42.5},
    }
    with _make_client(tmp_path) as client:
        first = client.post("/v1/incidents", json=payload, headers={"Idempotency-Key": "req-001"})
        assert first.status_code == 201
        data = first.json()
        assert data["severity"] == "critical"
        assert data["status"] == "escalated"
        assert data["triage_plan"]["cited_runbooks"][0]["runbook_id"] == "rb-sensor-drift"
        assert "[DRY-RUN]" in data["triage_plan"]["tool_dry_run_result"]

        # Replaying with the same Idempotency-Key must return the exact same record.
        second = client.post("/v1/incidents", json=payload, headers={"Idempotency-Key": "req-001"})
        assert second.status_code == 201
        assert second.json()["id"] == data["id"]

        stream = client.get(f"/v1/incidents/{data['id']}/stream")
        assert stream.status_code == 200
        assert "rb-sensor-drift" in stream.text
        assert '"stage": "decision"' in stream.text


def test_low_confidence_unknown_incident_escalates(tmp_path):
    payload = {
        "source_system": "legacy-printer-spooler",
        "title": "Strange yellow tint on calibration sheet",
        "description": "Paper alignment margin shifted slightly during morning print run.",
        "telemetry": {},
    }
    with _make_client(tmp_path) as client:
        resp = client.post("/v1/incidents", json=payload)
        assert resp.status_code == 201
        body = resp.json()
        assert body["triage_plan"]["requires_human_approval"] is True


def test_rate_limiter_enforces_429(tmp_path):
    with _make_client(tmp_path, max_requests=2) as client:
        assert client.get("/v1/incidents/999").status_code == 404
        assert client.get("/v1/incidents/999").status_code == 404
        blocked = client.get("/v1/incidents/999")
        assert blocked.status_code == 429
