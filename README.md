# Relay — Production AI Operations & Incident Triage Backend

**Relay** is a production-style AI-integrated operational incident triage backend built with **FastAPI**, **SQLAlchemy**, **Pydantic v2**, and **Scikit-learn**. It features idempotent ingestion, **API-key RBAC** (`viewer` / `operator` / `admin`), a thread-safe **Circuit Breaker**, **live runbook hot-reloading** (`POST /v1/runbooks`), **paginated incident filtering**, **async exponential-backoff retry + dead-letter queue** (`AsyncRetryDispatcher`), human approval/resolution workflows, immutable SQL audit logs, SSE streaming, sliding-window rate limiting, and Prometheus `/metrics`.

## Architecture & Request Lifecycle

```mermaid
sequenceDiagram
    participant AD as Admin (X-API-Key)
    participant GW as Field Gateway
    participant MW as RateLimiter + RequestID
    participant CB as CircuitBreaker + HybridRetriever
    participant DB as SQLAlchemy (Incidents + AuditLog)
    participant DLQ as AsyncRetryDispatcher

    AD->>CB: POST /v1/runbooks (Hot-Reload Index)
    GW->>MW: POST /v1/incidents (Idempotency-Key)
    MW->>CB: Rank Runbooks (0.70 TF-IDF + 0.30 Jaccard)
    CB->>DB: Persist TriageActionPlan + AuditLog
    DB->>DLQ: Async Retry with Exponential Backoff -> DLQ
```

## Module Breakdown

| Module | Responsibility |
| :--- | :--- |
| `src/relay/auth.py` | `X-API-Key` RBAC (`viewer`, `operator`, `admin`) enforcing `401`/`403` guards across transitions and admin runbook reloads. |
| `src/relay/ai/circuit.py` | Thread-safe `CircuitBreaker` (`CLOSED -> OPEN -> HALF_OPEN`) with deterministic fallback accounting. |
| `src/relay/ai/retriever.py` | `HybridRunbookRetriever` blending unigram+bigram TF-IDF cosine (`0.70`) with token Jaccard overlap (`0.30`). |
| `src/relay/ai/triage.py` | `TriageEngine` generating schema-validated `TriageActionPlan` outputs, confidence escalation gates, and read-only diagnostic dry-runs. |
| `src/relay/worker.py` | `AsyncRetryDispatcher` providing bounded exponential-backoff retries and dead-letter queue (DLQ) capture. |
| `src/relay/models.py` & `database.py` | SQLAlchemy ORM (`incidents`, `runbooks`, `audit_logs`) with unique `idempotency_key` constraint. |
| `src/relay/middleware.py` | `X-Request-ID` log correlation (`contextvars`) and sliding-window IP rate limiter (`HTTP 429`). |
| `src/relay/app.py` | FastAPI endpoints (`/health`, `/metrics`, `/v1/runbooks`, `/v1/incidents` paginated + filtered, `/approve`, `/resolve`, `/audit`, `/stream`). |

## Observed Benchmark & Verification Results (`6/6` Pytest Passing)

Measured via `pytest -v` and a 100-request sequential `POST /v1/incidents` throughput run (see [benchmarks_result.json](benchmarks_result.json)):

| Check / Benchmark | Observed Result |
| :--- | :--- |
| **Pytest Integration Suite** | **6 / 6 passing** (`idempotency`, `RBAC 403/200/201`, `live runbook hot-reload`, `pagination & filtering`, `CircuitBreaker`, `AsyncRetryDispatcher DLQ`, `429 rate limiting`) |
| **100 End-to-End Triaged Requests** | **`p50 = 18.87 ms`**, **`p95 = 21.37 ms`**, `p99 = 23.00 ms` |

## Quickstart & Docker
```bash
pip install -e ".[dev]"
pytest -v
uvicorn relay.app:app --host 0.0.0.0 --port 8000
```
