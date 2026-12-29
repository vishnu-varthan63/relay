# Relay — AI-Integrated Operational Incident Triage Backend

**Relay** is a production-style AI-integrated operational backend built with **FastAPI**, **SQLAlchemy**, **Pydantic v2**, and **Scikit-learn**. It ingests field/service incidents idempotently, retrieves matching operational runbooks using a hybrid semantic + lexical ranker, generates schema-validated action plans with human-approval escalation gates, executes safe read-only diagnostic dry-runs, and streams workflow stages over Server-Sent Events (SSE).

## Architecture

```mermaid
flowchart LR
    A["Client / Field Gateway<br/>POST /v1/incidents + Idempotency-Key"] --> B["Middleware<br/>X-Request-ID + Sliding-Window Rate Limiter"]
    B --> C["Hybrid Runbook Retriever<br/>0.70 TF-IDF Cosine + 0.30 Jaccard"]
    C --> D["TriageEngine<br/>Severity + Confidence + Escalation Gate"]
    D --> E["Read-Only Diagnostic Dry-Run"]
    D --> F["SQLAlchemy Persistence + SSE Stream"]
```

## Module Breakdown

| Module | Responsibility |
| :--- | :--- |
| `src/relay/config.py` | Environment-driven `Settings` via `pydantic-settings` (`RELAY_*`). |
| `src/relay/logging_setup.py` | Single-line JSON structured logger with `contextvars`-propagated `X-Request-ID`. |
| `src/relay/models.py` | SQLAlchemy ORM tables (`incidents`, `runbooks`) with unique `idempotency_key` constraint + Pydantic v2 API/triage schemas. |
| `src/relay/database.py` | SQLAlchemy engine/session factory and idempotent seeding of operational runbooks (`rb-db-pool`, `rb-redis-oom`, `rb-sensor-drift`, `rb-llm-timeout`). |
| `src/relay/ai/retriever.py` | `HybridRunbookRetriever` blending unigram+bigram TF-IDF cosine similarity (`0.70`) with token Jaccard overlap (`0.30`). |
| `src/relay/ai/triage.py` | `TriageEngine` enforcing schema-validated `TriageActionPlan`, mandatory escalation on high/critical or low-confidence incidents, and read-only tool dry-runs. |
| `src/relay/middleware.py` | Thread-safe sliding-window IP rate limiter (`HTTP 429`) and `X-Request-ID` correlation middleware. |
| `src/relay/app.py` | FastAPI endpoints (`/health`, `/v1/incidents`, `/v1/incidents/{id}`, `/v1/incidents/{id}/stream`). |

## Observed Benchmark & Test Results

Measured via `pytest -v` and a 100-request sequential `POST /v1/incidents` throughput run (see [benchmarks_result.json](benchmarks_result.json)):

| Check / Benchmark | Observed Result |
| :--- | :--- |
| **Pytest Integration Suite** | **4 / 4 passing** (`test_health_and_runbooks_seeded`, `test_idempotent_incident_triage_and_streaming`, `test_low_confidence_unknown_incident_escalates`, `test_rate_limiter_enforces_429`) |
| **100 End-to-End Triaged Requests** | **`p50 = 22.76 ms`**, **`p95 = 26.85 ms`**, `p99 = 40.19 ms` |

## Quickstart & API Example

```bash
pip install -e ".[dev]"
pytest -v
uvicorn relay.app:app --host 0.0.0.0 --port 8000
```

```bash
curl -X POST http://127.0.0.1:8000/v1/incidents \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: req-001" \
  -d '{
    "source_system": "auv-telemetry-gw",
    "title": "IMU heading drift and sensor packet drop",
    "description": "Experiencing IMU drift with serial checksum mismatch and telemetry heartbeat gaps.",
    "telemetry": {"packet_drop_pct": 8.4, "depth_m": 42.5}
  }'
```

## Docker
```bash
docker compose up --build
```
