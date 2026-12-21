"""
Extension hooks called from the API layer.

Contract: these functions annotate and record; they never change a compliance
status, and they never raise (a failure here must not break an analysis or a
reviewer edit). Set EXTENSIONS_ENABLED=false to bypass all of it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from backend.config import get_settings
from backend.tools.logging_config import get_logger

logger = get_logger(__name__)


def enabled() -> bool:
    return bool(get_settings().extensions_enabled)


def enrich_report(report: dict[str, Any]) -> None:
    """Add report['triage'] (read-only annotation of compliance.rule_results)."""
    if not enabled():
        return
    try:
        from backend.decision_support import build_triage

        report["triage"] = build_triage((report.get("compliance") or {}).get("rule_results", []))
    except Exception:  # noqa: BLE001
        logger.exception("triage enrichment failed (verdicts unaffected)")


def after_job(job_id: str, report: dict[str, Any], created_at: Optional[str] = None) -> None:
    if not enabled():
        return
    try:
        from backend.mis import connect, record_job
        from backend.twin import append_state

        duration = None
        if created_at:
            duration = (datetime.now(timezone.utc) - datetime.fromisoformat(created_at)).total_seconds()
        with connect() as conn:
            record_job(conn, job_id, report, twin_id=job_id, duration_s=duration)
            append_state(conn, job_id, report, trigger="extraction", job_id=job_id)
    except Exception:  # noqa: BLE001
        logger.exception("MIS/twin recording failed for job %s (analysis unaffected)", job_id)


def after_edit(job_id: str, report: dict[str, Any], reviewer: Optional[str], fields: list[str], note: Optional[str]) -> None:
    if not enabled():
        return
    try:
        from backend.mis import connect, record_edit
        from backend.twin import append_state

        with connect() as conn:
            row = conn.execute("SELECT twin_id FROM submissions WHERE job_id=?", (job_id,)).fetchone()
            twin_id = row["twin_id"] if row else job_id
            record_edit(conn, job_id, report, reviewer, fields, note)
            append_state(conn, twin_id, report, trigger="reviewer_edit", actor=reviewer, note=note, job_id=job_id)
    except Exception:  # noqa: BLE001
        logger.exception("MIS/twin recording failed for edit on %s (edit unaffected)", job_id)
