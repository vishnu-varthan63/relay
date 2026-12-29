# Relay — Production AI Operations & Incident Triage Backend

**Relay** is a production-style AI-integrated operational incident triage backend built with **FastAPI**, **SQLAlchemy**, **Pydantic v2**, and **Scikit-learn**. It features idempotent ingestion, API-key RBAC (`viewer` / `operator` / `admin`), a thread-safe **Circuit Breaker** (`CLOSED -> OPEN -> HALF_OPEN`), hybrid semantic + lexical runbook retrieval, human-in-the-loop approval & resolution state transitions, an immutable SQL audit trail, SSE streaming, sliding-window rate limiting, and Prometheus `/metrics`.

## Architecture & Request Lifecycle

```mermaid
sequenceDiagram
    participant GW as Field Gateway
    participant MW as RateLimiter + RequestID
    participant CB as CircuitBreaker + HybridRetriever
    participant DB as SQLAlchemy (Incidents + AuditLog)
    participant OP as Operator (X-API-Key)

    GW->>MW: POST /v1/incidents (Idempotency-Key)
    MW->>CB: Rank Runbooks (0.70 TF-IDF + 0.30 Jaccard)
    CB->>DB: Persist TriageActionPlan + AuditLog("incident_triaged")
    DB-->>GW: 201 Created (escalated / triaged)
    OP->>DB: POST /v1/incidents/{id}/approve (operator/admin)
    OP->>DB: POST /v1/incidents/{id}/resolve (operator/admin)
```

## Module Breakdown

| Module | Responsibility |
| :--- | :--- |
| `src/relay/auth.py` | `X-API-Key` role resolution (`viewer`, `operator`, `admin`) enforcing `401`/`403` guards on approval & resolution transitions. |
| `src/relay/ai/circuit.py` | Thread-safe `CircuitBreaker` state machine (`CLOSED -> OPEN -> HALF_OPEN`) with automatic deterministic fallback counting. |
| `src/relay/ai/retriever.py` | `HybridRunbookRetriever` blending unigram+bigram TF-IDF cosine similarity (`0.70`) with exact-token Jaccard overlap (`0.30`). |
| `src/relay/ai/triage.py` | `TriageEngine` producing schema-validated `TriageActionPlan` outputs, confidence/severity escalation gates, and safe read-only diagnostic dry-runs. |
| `src/relay/models.py` & `database.py` | SQLAlchemy ORM (`incidents`, `runbooks`, `audit_logs`) with unique `idempotency_key` enforcement and baseline runbook seeding. |
| `src/relay/middleware.py` | `X-Request-ID` log correlation (`contextvars`) and sliding-window IP rate limiter (`HTTP 429`). |
| `src/relay/app.py` | FastAPI endpoints (`/health`, `/metrics`, `/v1/incidents`, `/v1/incidents/{id}/approve`, `/resolve`, `/audit`, `/stream`). |

## Observed Benchmark & Verification Results

Measured via `pytest -v` and a 100-request sequential `POST /v1/incidents` throughput run (see [benchmarks_result.json](benchmarks_result.json)):

| Check / Benchmark | Observed Result |
| :--- | :--- |
| **Pytest Integration Suite** | **4 / 4 passing** (`idempotency`, `RBAC 403/200`, `audit trail`, `CircuitBreaker OPEN transition`, `429 rate limiting`) |
| **100 End-to-End Triaged Requests** | **`p50 = 18.74 ms`**, **`p95 = 21.97 ms`**, `p99 = 24.93 ms` |

## Quickstart & Docker

```bash
pip install -e ".[dev]"
pytest -v
uvicorn relay.app:app --host 0.0.0.0 --port 8000
```

```bash
docker compose up --build
```
