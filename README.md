# Relay

**AI-integrated operational incident & field-ops triage backend** built with FastAPI, SQLAlchemy, hybrid TF-IDF/lexical runbook retrieval, schema-validated action plans, idempotent ingestion, sliding-window rate limiting, and Server-Sent Events (SSE).

## Architecture
- `relay/app.py`: FastAPI endpoints (`/health`, `/v1/incidents`, `/v1/incidents/{id}`, `/v1/incidents/{id}/stream`)
- `relay/ai/retriever.py`: Hybrid semantic (TF-IDF cosine) + exact-token lexical runbook ranking
- `relay/ai/triage.py`: Schema-validated `TriageActionPlan` generator with confidence/severity escalation gates & safe read-only tool dry-runs
- `relay/middleware.py`: `X-Request-ID` correlation + sliding-window IP rate limiter
- `relay/models.py` & `relay/database.py`: SQLAlchemy ORM with `Idempotency-Key` uniqueness

## Quick Start
```bash
pip install -e ".[dev]"
pytest -v
uvicorn relay.app:app --reload
```
