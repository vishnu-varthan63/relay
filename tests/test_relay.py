"""Integration, RBAC, circuit-breaker, audit trail, and resilience tests for Relay."""

import asyncio

from fastapi.testclient import TestClient

from relay.ai.circuit import BreakerState, CircuitBreaker
from relay.app import create_app
from relay.config import Settings
from relay.worker import AsyncRetryDispatcher, DispatchJob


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
        assert body["circuit_state"] == "closed"
        assert "X-Request-ID" in resp.headers


def test_idempotent_triage_rbac_approval_audit_and_metrics(tmp_path):
    payload = {
        "source_system": "auv-telemetry-gw",
        "title": "IMU heading drift and sensor packet drop",
        "description": "Experiencing IMU drift with serial checksum mismatch and telemetry heartbeat gaps.",
        "telemetry": {"packet_drop_pct": 8.4, "depth_m": 42.5},
    }
    with _make_client(tmp_path) as client:
        first = client.post("/v1/incidents", json=payload, headers={"Idempotency-Key": "req-001"})
        assert first.status_code == 201
        inc_id = first.json()["id"]
        assert first.json()["status"] == "escalated"

        # Replay returns exact same record
        second = client.post("/v1/incidents", json=payload, headers={"Idempotency-Key": "req-001"})
        assert second.json()["id"] == inc_id

        # Viewer role cannot approve escalated action
        denied = client.post(
            f"/v1/incidents/{inc_id}/approve",
            json={"note": "Attempt viewer approval"},
            headers={"X-API-Key": "relay-viewer-dev"},
        )
        assert denied.status_code == 403

        # Operator role approves and resolves
        approved = client.post(
            f"/v1/incidents/{inc_id}/approve",
            json={"note": "Verified calibration check"},
            headers={"X-API-Key": "relay-operator-dev"},
        )
        assert approved.status_code == 200
        assert approved.json()["status"] == "approved"

        resolved = client.post(
            f"/v1/incidents/{inc_id}/resolve",
            json={"note": "Telemetry nominal after recalibration"},
            headers={"X-API-Key": "relay-admin-dev"},
        )
        assert resolved.status_code == 200
        assert resolved.json()["status"] == "resolved"

        audit = client.get(f"/v1/incidents/{inc_id}/audit")
        assert audit.status_code == 200
        assert [e["event_type"] for e in audit.json()] == [
            "incident_triaged",
            "operator_approved",
            "incident_resolved",
        ]

        metrics = client.get("/metrics")
        assert "relay_incidents_approved_total 1" in metrics.text
        assert "relay_incidents_resolved_total 1" in metrics.text


def test_circuit_breaker_opens_after_threshold():
    cb = CircuitBreaker(failure_threshold=2, recovery_timeout_s=60.0)

    def fail():
        raise RuntimeError("upstream 504")

    val1, used_fb1 = cb.execute(fail, lambda: "fallback")
    assert val1 == "fallback" and used_fb1 is True
    assert cb.current_state() == BreakerState.CLOSED

    val2, used_fb2 = cb.execute(fail, lambda: "fallback")
    assert val2 == "fallback" and used_fb2 is True
    assert cb.current_state() == BreakerState.OPEN


def test_rate_limiter_enforces_429(tmp_path):
    with _make_client(tmp_path, max_requests=2) as client:
        assert client.get("/v1/incidents/999").status_code == 404
        assert client.get("/v1/incidents/999").status_code == 404
        blocked = client.get("/v1/incidents/999")
        assert blocked.status_code == 429


def test_pagination_filtering_and_admin_runbook_hot_reload(tmp_path):
    with _make_client(tmp_path) as client:
        forbidden = client.post(
            "/v1/runbooks",
            json={
                "id": "rb-dvl-lock",
                "domain": "navigation",
                "title": "DVL Bottom-Lock Recovery",
                "content": "Switch to dead-reckoning INS when DVL bottom lock drops in turbid water.",
                "recommended_action": "enable_ins_dead_reckoning",
            },
            headers={"X-API-Key": "relay-operator-dev"},
        )
        assert forbidden.status_code == 403

        created = client.post(
            "/v1/runbooks",
            json={
                "id": "rb-dvl-lock",
                "domain": "navigation",
                "title": "DVL Bottom-Lock Recovery",
                "content": "Switch to dead-reckoning INS when DVL bottom lock drops in turbid water.",
                "recommended_action": "enable_ins_dead_reckoning",
            },
            headers={"X-API-Key": "relay-admin-dev"},
        )
        assert created.status_code == 201
        assert created.json()["total_runbooks"] >= 5

        triage = client.post(
            "/v1/incidents",
            json={
                "source_system": "auv-nav",
                "title": "DVL bottom lock dropped in turbid harbour",
                "description": "Doppler velocity lock lost; dead-reckoning transition required.",
                "telemetry": {"packet_drop_pct": 6.0},
            },
        )
        assert triage.status_code == 201
        assert triage.json()["triage_plan"]["cited_runbooks"][0]["runbook_id"] == "rb-dvl-lock"

        filtered = client.get("/v1/incidents?status=escalated&severity=critical&limit=10")
        assert filtered.status_code == 200
        assert len(filtered.json()) == 1


def test_async_retry_dispatcher_routes_permanent_failures_to_dlq():
    dispatcher = AsyncRetryDispatcher(max_retries=2, base_delay_s=0.001)
    attempts = {"n": 0}

    async def flaky_then_ok(_job: DispatchJob):
        attempts["n"] += 1
        if attempts["n"] < 2:
            raise RuntimeError("transient 503")

    async def always_fail(_job: DispatchJob):
        raise RuntimeError("permanent 500")

    ok = asyncio.run(dispatcher.dispatch_with_retry(DispatchJob(1, "triaged", {}), flaky_then_ok))
    bad = asyncio.run(dispatcher.dispatch_with_retry(DispatchJob(2, "triaged", {}), always_fail))
    assert ok is True
    assert bad is False
    assert dispatcher.stats.delivered == 1
    assert dispatcher.stats.dead_lettered == 1
