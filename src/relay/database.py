"""Database engine, session lifecycle, and default operational runbooks."""

from collections.abc import Generator

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from relay.models import Base, RunbookORM

DEFAULT_RUNBOOKS: list[dict[str, str | int]] = [
    {
        "id": "rb-db-pool",
        "domain": "backend-database",
        "title": "PostgreSQL Connection Pool Saturation",
        "content": (
            "Symptoms include high checkout latency, QueuePool limit overflow, connection timeout errors, "
            "and elevated active transaction counts. Inspect pg_stat_activity, verify idle-in-transaction timeouts, "
            "and throttle upstream batch workers before increasing pool_size."
        ),
        "recommended_action": "inspect_db_pool_and_throttle_workers",
        "safe_for_auto_dry_run": 1,
    },
    {
        "id": "rb-redis-oom",
        "domain": "cache-queue",
        "title": "Redis Memory Pressure and Queue Backlog",
        "content": (
            "Symptoms include OOM command not allowed, evicted_keys spike, stream consumer lag, and job retry storms. "
            "Verify maxmemory-policy, trim stale consumer group entries, and shed non-critical cache writes."
        ),
        "recommended_action": "trim_stale_stream_consumers",
        "safe_for_auto_dry_run": 1,
    },
    {
        "id": "rb-sensor-drift",
        "domain": "field-telemetry",
        "title": "Subsea / Field Sensor Packet Drop and IMU Drift",
        "content": (
            "Symptoms include IMU heading drift, depth/pressure sensor spikes, serial checksum mismatches, "
            "and telemetry heartbeat gaps during field deployment. Capture raw frame logs, switch to Kalman fallback, "
            "and flag hardware subsystem check before continuing mission ops."
        ),
        "recommended_action": "capture_telemetry_snapshot_and_flag_calibration",
        "safe_for_auto_dry_run": 1,
    },
    {
        "id": "rb-llm-timeout",
        "domain": "ai-inference",
        "title": "Upstream Model Inference Timeout and Schema Drift",
        "content": (
            "Symptoms include p95 inference latency above SLA, HTTP 429/504 upstream errors, or invalid JSON tool outputs. "
            "Engage circuit breaker, fall back to deterministic rule/TF-IDF scorer, and log prompt hash for offline eval."
        ),
        "recommended_action": "engage_inference_fallback_circuit",
        "safe_for_auto_dry_run": 1,
    },
]


def create_session_factory(database_url: str) -> tuple[object, sessionmaker[Session]]:
    """Build SQLAlchemy engine and session factory with SQLite thread safety handled."""
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    engine = create_engine(database_url, connect_args=connect_args, future=True)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False, class_=Session)
    seed_default_runbooks(factory)
    return engine, factory


def seed_default_runbooks(factory: sessionmaker[Session]) -> None:
    """Insert baseline operational runbooks idempotently."""
    with factory() as session:
        existing_ids = set(session.scalars(select(RunbookORM.id)).all())
        for item in DEFAULT_RUNBOOKS:
            if item["id"] not in existing_ids:
                session.add(RunbookORM(**item))
        session.commit()


def iter_session(factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    """Yield a transactional SQLAlchemy session."""
    session = factory()
    try:
        yield session
    finally:
        session.close()
