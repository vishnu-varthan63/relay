"""FastAPI entrypoint for Relay incident ingestion, AI triage, and SSE streaming."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from relay.ai.retriever import HybridRunbookRetriever
from relay.ai.triage import TriageEngine
from relay.config import Settings, get_settings
from relay.database import create_session_factory, iter_session
from relay.logging_setup import configure_logging
from relay.middleware import RequestIdMiddleware, SlidingWindowRateLimiter
from relay.models import (
    IncidentCreate,
    IncidentORM,
    IncidentResponse,
    IncidentStatus,
    RunbookORM,
    Severity,
    TriageActionPlan,
)

logger = logging.getLogger(__name__)


def _to_response(row: IncidentORM) -> IncidentResponse:
    plan = TriageActionPlan.model_validate_json(row.triage_json) if row.triage_json else None
    return IncidentResponse(
        id=row.id,
        source_system=row.source_system,
        title=row.title,
        description=row.description,
        severity=Severity(row.severity),
        status=IncidentStatus(row.status),
        confidence=row.confidence,
        triage_plan=plan,
        created_at=row.created_at,
    )


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    """Application factory supporting isolated test databases and settings."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    engine, session_factory = create_session_factory(cfg.database_url)

    with session_factory() as session:
        runbooks = list(session.scalars(select(RunbookORM)).all())
    retriever = HybridRunbookRetriever(runbooks)
    triage_engine = TriageEngine(
        retriever=retriever,
        escalation_threshold=cfg.confidence_escalation_threshold,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        logger.info("Relay service starting up")
        yield
        engine.dispose()
        logger.info("Relay service shut down")

    app = FastAPI(title="Relay AI Operations Backend", version="0.1.0", lifespan=lifespan)
    app.state.session_factory = session_factory
    app.state.triage_engine = triage_engine

    app.add_middleware(
        SlidingWindowRateLimiter,
        max_requests=cfg.rate_limit_requests,
        window_seconds=cfg.rate_limit_window_seconds,
    )
    app.add_middleware(RequestIdMiddleware)

    def get_db():
        yield from iter_session(app.state.session_factory)

    @app.get("/health")
    def health(db: Session = Depends(get_db)) -> dict[str, str | int]:
        runbook_count = len(db.scalars(select(RunbookORM.id)).all())
        return {"status": "ok", "service": cfg.app_name, "runbooks_indexed": runbook_count}

    @app.post(
        "/v1/incidents",
        response_model=IncidentResponse,
        status_code=status.HTTP_201_CREATED,
    )
    def create_and_triage_incident(
        payload: IncidentCreate,
        idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
        db: Session = Depends(get_db),
    ) -> IncidentResponse:
        if idempotency_key:
            existing = db.scalar(
                select(IncidentORM).where(IncidentORM.idempotency_key == idempotency_key)
            )
            if existing is not None:
                logger.info("Returning idempotent incident id=%s", existing.id)
                return _to_response(existing)

        plan = app.state.triage_engine.evaluate(payload)
        incident_status = (
            IncidentStatus.ESCALATED if plan.requires_human_approval else IncidentStatus.TRIAGED
        )
        row = IncidentORM(
            idempotency_key=idempotency_key,
            source_system=payload.source_system,
            title=payload.title,
            description=payload.description,
            telemetry_json=json.dumps(payload.telemetry),
            severity=plan.severity.value,
            status=incident_status.value,
            triage_json=plan.model_dump_json(),
            confidence=plan.confidence,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        logger.info(
            "Triaged incident id=%s severity=%s confidence=%.4f",
            row.id,
            row.severity,
            row.confidence or 0.0,
        )
        return _to_response(row)

    @app.get("/v1/incidents/{incident_id}", response_model=IncidentResponse)
    def get_incident(incident_id: int, db: Session = Depends(get_db)) -> IncidentResponse:
        row = db.get(IncidentORM, incident_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        return _to_response(row)

    @app.get("/v1/incidents/{incident_id}/stream")
    async def stream_incident_events(incident_id: int, db: Session = Depends(get_db)):
        row = db.get(IncidentORM, incident_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        parsed = _to_response(row)

        async def event_generator():
            steps = [
                {"stage": "ingested", "incident_id": parsed.id, "source": parsed.source_system},
                {
                    "stage": "retrieved",
                    "cited_runbooks": [
                        hit.runbook_id
                        for hit in (parsed.triage_plan.cited_runbooks if parsed.triage_plan else [])
                    ],
                },
                {
                    "stage": "decision",
                    "severity": parsed.severity.value,
                    "status": parsed.status.value,
                    "confidence": parsed.confidence,
                    "requires_human_approval": (
                        parsed.triage_plan.requires_human_approval if parsed.triage_plan else True
                    ),
                },
            ]
            for step in steps:
                yield f"data: {json.dumps(step)}\n\n"
                await asyncio.sleep(0.01)

        return StreamingResponse(event_generator(), media_type="text/event-stream")

    return app


app = create_app()
