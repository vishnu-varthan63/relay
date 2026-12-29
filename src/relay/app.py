"""FastAPI entrypoint for Relay incident ingestion, AI triage, RBAC approval, audit & SSE."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from relay.ai.circuit import BreakerState, CircuitBreaker
from relay.ai.retriever import HybridRunbookRetriever
from relay.ai.triage import TriageEngine
from relay.auth import Role, require_admin, require_operator_or_admin, resolve_role
from relay.config import Settings, get_settings
from relay.database import create_session_factory, iter_session
from relay.logging_setup import configure_logging
from relay.middleware import RequestIdMiddleware, SlidingWindowRateLimiter
from relay.models import (
    AuditEntryResponse,
    AuditLogORM,
    IncidentCreate,
    IncidentORM,
    IncidentResponse,
    IncidentStatus,
    RunbookCreate,
    RunbookORM,
    Severity,
    TransitionRequest,
    TriageActionPlan,
)
from relay.worker import AsyncRetryDispatcher, DispatchJob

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
    """Application factory supporting isolated test databases, RBAC, and circuit breaker."""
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
    breaker = CircuitBreaker(failure_threshold=3, recovery_timeout_s=30.0)
    dispatcher = AsyncRetryDispatcher(max_retries=2)
    counters = {"triaged": 0, "escalated": 0, "approved": 0, "resolved": 0}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        logger.info("Relay service starting up")
        yield
        engine.dispose()
        logger.info("Relay service shut down")

    app = FastAPI(title="Relay AI Operations Backend", version="0.2.0", lifespan=lifespan)
    app.state.session_factory = session_factory
    app.state.triage_engine = triage_engine
    app.state.breaker = breaker
    app.state.dispatcher = dispatcher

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
        return {
            "status": "ok",
            "service": cfg.app_name,
            "version": "0.2.0",
            "runbooks_indexed": runbook_count,
            "circuit_state": breaker.current_state().value,
        }

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics() -> str:
        breaker_open = 1 if breaker.current_state() == BreakerState.OPEN else 0
        return (
            f"relay_incidents_triaged_total {counters['triaged']}\n"
            f"relay_incidents_escalated_total {counters['escalated']}\n"
            f"relay_incidents_approved_total {counters['approved']}\n"
            f"relay_incidents_resolved_total {counters['resolved']}\n"
            f"relay_circuit_fallback_total {breaker.fallback_count}\n"
            f"relay_circuit_open {breaker_open}\n"
        )

    @app.post(
        "/v1/incidents",
        response_model=IncidentResponse,
        status_code=status.HTTP_201_CREATED,
    )
    def create_and_triage_incident(
        payload: IncidentCreate,
        idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
        role: Role = Depends(resolve_role),
        db: Session = Depends(get_db),
    ) -> IncidentResponse:
        if idempotency_key:
            existing = db.scalar(
                select(IncidentORM).where(IncidentORM.idempotency_key == idempotency_key)
            )
            if existing is not None:
                logger.info("Returning idempotent incident id=%s", existing.id)
                return _to_response(existing)

        plan, used_fallback = breaker.execute(
            primary_fn=lambda: app.state.triage_engine.evaluate(payload),
            fallback_fn=lambda: app.state.triage_engine.evaluate(payload),
        )
        plan = plan.model_copy(update={"used_circuit_fallback": used_fallback})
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
        db.flush()
        db.add(
            AuditLogORM(
                incident_id=row.id,
                actor_role=role.value,
                event_type="incident_triaged",
                detail=f"status={incident_status.value} severity={plan.severity.value} confidence={plan.confidence:.4f}",
            )
        )
        db.commit()
        db.refresh(row)

        counters["triaged"] += 1
        if incident_status == IncidentStatus.ESCALATED:
            counters["escalated"] += 1
        return _to_response(row)

    @app.get("/v1/incidents", response_model=list[IncidentResponse])
    def list_incidents(
        status_filter: Optional[IncidentStatus] = Query(default=None, alias="status"),
        severity_filter: Optional[Severity] = Query(default=None, alias="severity"),
        source_system: Optional[str] = Query(default=None),
        limit: int = Query(default=25, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        db: Session = Depends(get_db),
    ) -> list[IncidentResponse]:
        stmt = select(IncidentORM).order_by(IncidentORM.id.desc())
        if status_filter is not None:
            stmt = stmt.where(IncidentORM.status == status_filter.value)
        if severity_filter is not None:
            stmt = stmt.where(IncidentORM.severity == severity_filter.value)
        if source_system is not None:
            stmt = stmt.where(IncidentORM.source_system == source_system)
        rows = list(db.scalars(stmt.offset(offset).limit(limit)).all())
        return [_to_response(r) for r in rows]

    @app.post("/v1/runbooks", status_code=status.HTTP_201_CREATED)
    def add_and_reload_runbook(
        payload: RunbookCreate,
        _admin: Role = Depends(require_admin),
        db: Session = Depends(get_db),
    ) -> dict[str, str | int]:
        if db.get(RunbookORM, payload.id) is not None:
            raise HTTPException(status_code=409, detail="Runbook ID already exists.")
        db.add(RunbookORM(**payload.model_dump(), safe_for_auto_dry_run=1))
        db.commit()
        all_runbooks = list(db.scalars(select(RunbookORM)).all())
        new_retriever = HybridRunbookRetriever(all_runbooks)
        app.state.triage_engine = TriageEngine(
            retriever=new_retriever,
            escalation_threshold=cfg.confidence_escalation_threshold,
        )
        return {"status": "reloaded", "runbook_id": payload.id, "total_runbooks": len(all_runbooks)}

    @app.get("/v1/incidents/{incident_id}", response_model=IncidentResponse)
    def get_incident(incident_id: int, db: Session = Depends(get_db)) -> IncidentResponse:
        row = db.get(IncidentORM, incident_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        return _to_response(row)

    @app.post("/v1/incidents/{incident_id}/approve", response_model=IncidentResponse)
    def approve_incident(
        incident_id: int,
        req: TransitionRequest,
        role: Role = Depends(require_operator_or_admin),
        db: Session = Depends(get_db),
    ) -> IncidentResponse:
        row = db.get(IncidentORM, incident_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        if row.status == IncidentStatus.RESOLVED.value:
            raise HTTPException(status_code=409, detail="Incident is already resolved.")
        row.status = IncidentStatus.APPROVED.value
        db.add(
            AuditLogORM(
                incident_id=row.id,
                actor_role=role.value,
                event_type="operator_approved",
                detail=req.note,
            )
        )
        db.commit()
        db.refresh(row)
        counters["approved"] += 1
        return _to_response(row)

    @app.post("/v1/incidents/{incident_id}/resolve", response_model=IncidentResponse)
    def resolve_incident(
        incident_id: int,
        req: TransitionRequest,
        role: Role = Depends(require_operator_or_admin),
        db: Session = Depends(get_db),
    ) -> IncidentResponse:
        row = db.get(IncidentORM, incident_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        row.status = IncidentStatus.RESOLVED.value
        db.add(
            AuditLogORM(
                incident_id=row.id,
                actor_role=role.value,
                event_type="incident_resolved",
                detail=req.note,
            )
        )
        db.commit()
        db.refresh(row)
        counters["resolved"] += 1
        return _to_response(row)

    @app.get("/v1/incidents/{incident_id}/audit", response_model=list[AuditEntryResponse])
    def get_incident_audit(incident_id: int, db: Session = Depends(get_db)) -> list[AuditEntryResponse]:
        row = db.get(IncidentORM, incident_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        entries = list(
            db.scalars(
                select(AuditLogORM)
                .where(AuditLogORM.incident_id == incident_id)
                .order_by(AuditLogORM.id)
            ).all()
        )
        return [AuditEntryResponse.model_validate(e) for e in entries]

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
