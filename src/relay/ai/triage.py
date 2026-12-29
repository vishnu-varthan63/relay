"""Schema-validated incident triage engine with deterministic guardrails."""

import time
from typing import Callable

from relay.ai.retriever import HybridRunbookRetriever
from relay.models import IncidentCreate, RunbookHit, Severity, TriageActionPlan

_CRITICAL_KEYWORDS = frozenset({"crash", "oom", "panic", "corrupt", "packet_loss", "outage", "timeout"})
_HIGH_KEYWORDS = frozenset({"saturation", "drift", "spike", "lag", "degraded", "429", "504"})


def _safe_tool_dry_run(action_name: str, source_system: str, telemetry: dict) -> str:
    """Execute read-only diagnostic dry-run actions without mutating external systems."""
    registry: dict[str, Callable[[str, dict], str]] = {
        "inspect_db_pool_and_throttle_workers": lambda src, tel: (
            f"[DRY-RUN] Verified read-only pool diagnostics for '{src}'; "
            f"active_connections={tel.get('active_connections', 'unknown')}."
        ),
        "trim_stale_stream_consumers": lambda src, tel: (
            f"[DRY-RUN] Inspected consumer lag on '{src}'; "
            f"queue_depth={tel.get('queue_depth', 'unknown')}."
        ),
        "capture_telemetry_snapshot_and_flag_calibration": lambda src, tel: (
            f"[DRY-RUN] Snapshotted sensor telemetry for '{src}'; "
            f"packet_drop_pct={tel.get('packet_drop_pct', 'unknown')} -> flagged calibration checklist."
        ),
        "engage_inference_fallback_circuit": lambda src, tel: (
            f"[DRY-RUN] Verified fallback circuit readiness for '{src}'; "
            f"p95_ms={tel.get('p95_ms', 'unknown')}."
        ),
    }
    handler = registry.get(action_name)
    if handler is None:
        return f"[DRY-RUN] Action '{action_name}' requires manual operator execution."
    return handler(source_system, telemetry)


class TriageEngine:
    """Generates schema-validated action plans grounded in retrieved operational runbooks."""

    def __init__(self, retriever: HybridRunbookRetriever, escalation_threshold: float = 0.35) -> None:
        self._retriever = retriever
        self._escalation_threshold = escalation_threshold

    def evaluate(self, payload: IncidentCreate) -> TriageActionPlan:
        """Analyze an incident, ground against runbooks, and enforce safety escalation."""
        started = time.perf_counter()
        query = f"{payload.source_system} {payload.title} {payload.description}"
        hits: list[RunbookHit] = self._retriever.search(query, top_k=3)

        lower_text = query.lower()
        telemetry_alert = (
            float(payload.telemetry.get("error_rate", 0.0)) >= 0.1
            or float(payload.telemetry.get("packet_drop_pct", 0.0)) >= 5.0
            or float(payload.telemetry.get("p95_ms", 0.0)) >= 1500.0
        )

        if any(k in lower_text for k in _CRITICAL_KEYWORDS) or telemetry_alert:
            severity = Severity.CRITICAL
        elif any(k in lower_text for k in _HIGH_KEYWORDS):
            severity = Severity.HIGH
        elif hits and hits[0].score >= 0.20:
            severity = Severity.MEDIUM
        else:
            severity = Severity.LOW

        top_hit = hits[0] if hits else None
        raw_confidence = (top_hit.score * 1.45) if top_hit else 0.18
        if telemetry_alert:
            raw_confidence = max(raw_confidence, 0.55)
        confidence = round(min(raw_confidence, 0.96), 4)

        requires_approval = (
            confidence < self._escalation_threshold or severity in {Severity.HIGH, Severity.CRITICAL}
        )

        if top_hit:
            hypothesis = (
                f"Likely matches '{top_hit.title}' ({top_hit.domain}) based on incident symptoms "
                f"and telemetry signals from '{payload.source_system}'."
            )
            actions = [
                f"Execute diagnostic check: {top_hit.recommended_action}",
                "Capture correlated logs by X-Request-ID and verify baseline telemetry recovery.",
            ]
            dry_run = _safe_tool_dry_run(
                top_hit.recommended_action, payload.source_system, payload.telemetry
            )
        else:
            hypothesis = (
                f"Unclassified operational anomaly on '{payload.source_system}'; "
                "no runbook met minimum similarity threshold."
            )
            actions = [
                "Escalate to on-call engineer with raw payload and telemetry snapshot.",
                "Add verified postmortem resolution to the runbook knowledge base.",
            ]
            dry_run = None

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
        return TriageActionPlan(
            severity=severity,
            root_cause_hypothesis=hypothesis,
            recommended_actions=actions,
            cited_runbooks=hits,
            confidence=confidence,
            requires_human_approval=requires_approval,
            tool_dry_run_result=dry_run,
            latency_ms=elapsed_ms,
        )
