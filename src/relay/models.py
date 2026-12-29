"""Domain schemas and SQLAlchemy ORM models for incidents and runbooks."""

from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """SQLAlchemy declarative base."""


class Severity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class IncidentStatus(str, Enum):
    OPEN = "open"
    TRIAGED = "triaged"
    ESCALATED = "escalated"
    RESOLVED = "resolved"


class IncidentORM(Base):
    """Persisted operational incident record."""

    __tablename__ = "incidents"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_incident_idempotency"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    source_system: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    telemetry_json: Mapped[str] = mapped_column(Text, default="{}")
    severity: Mapped[str] = mapped_column(String(16), default=Severity.MEDIUM.value)
    status: Mapped[str] = mapped_column(String(16), default=IncidentStatus.OPEN.value)
    triage_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class RunbookORM(Base):
    """Persisted operational runbook used for hybrid retrieval."""

    __tablename__ = "runbooks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    domain: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    recommended_action: Mapped[str] = mapped_column(String(128), nullable=False)
    safe_for_auto_dry_run: Mapped[int] = mapped_column(Integer, default=1)


class IncidentCreate(BaseModel):
    """Incoming incident payload."""

    source_system: str = Field(..., min_length=2, max_length=64)
    title: str = Field(..., min_length=3, max_length=200)
    description: str = Field(..., min_length=5, max_length=4000)
    telemetry: dict[str, float | int | str | bool] = Field(default_factory=dict)


class RunbookHit(BaseModel):
    """Ranked runbook match returned by the hybrid retriever."""

    runbook_id: str
    title: str
    domain: str
    score: float = Field(..., ge=0.0, le=1.0)
    recommended_action: str


class TriageActionPlan(BaseModel):
    """Schema-validated AI triage output with mandatory human escalation guardrails."""

    severity: Severity
    root_cause_hypothesis: str
    recommended_actions: list[str] = Field(..., min_length=1)
    cited_runbooks: list[RunbookHit] = Field(default_factory=list)
    confidence: float = Field(..., ge=0.0, le=1.0)
    requires_human_approval: bool
    tool_dry_run_result: Optional[str] = None
    latency_ms: float = Field(..., ge=0.0)


class IncidentResponse(BaseModel):
    """API representation of a stored and triaged incident."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    source_system: str
    title: str
    description: str
    severity: Severity
    status: IncidentStatus
    confidence: Optional[float] = None
    triage_plan: Optional[TriageActionPlan] = None
    created_at: datetime
