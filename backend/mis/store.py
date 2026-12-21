"""Write side of the MIS register. Every function is idempotent per (job_id, state)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from backend.interchange.exchange_json import plan_fields


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ref(name: Optional[str]) -> Optional[str]:
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:12] if name else None


def audit(conn: sqlite3.Connection, event: str, job_id: Optional[str] = None, twin_id: Optional[str] = None,
          actor: Optional[str] = None, detail: Optional[dict[str, Any]] = None) -> None:
    conn.execute("INSERT INTO audit_events (ts, job_id, twin_id, event, actor, detail) VALUES (?,?,?,?,?,?)",
                 (_now(), job_id, twin_id, event, actor, json.dumps(detail or {}, default=str)))


def _replace_outcomes(conn: sqlite3.Connection, job_id: str, report: dict[str, Any]) -> int:
    conn.execute("DELETE FROM rule_outcomes WHERE job_id=?", (job_id,))
    conn.execute("DELETE FROM field_confidence WHERE job_id=?", (job_id,))
    items = {i["rule_id"]: i for i in (report.get("triage") or {}).get("items", [])}
    n = 0
    for r in (report.get("compliance") or {}).get("rule_results", []):
        if r.get("status") == "NOT_APPLICABLE":
            continue
        t = items.get(r["rule_id"], {})
        conn.execute("INSERT INTO rule_outcomes VALUES (?,?,?,?,?,?,?)",
                     (job_id, r["rule_id"], r.get("source_field"), r["status"], t.get("quadrant"),
                      int(bool(t.get("near_threshold"))) if t else None, r.get("citation")))
        n += 1
    for f in plan_fields(report.get("plan") or {}):
        conn.execute("INSERT INTO field_confidence VALUES (?,?,?)", (job_id, f["path"], f["confidence"]["level"]))
    return n


def record_job(conn: sqlite3.Connection, job_id: str, report: dict[str, Any], twin_id: Optional[str] = None,
               duration_s: Optional[float] = None) -> None:
    pipe = report.get("pipeline") or {}
    status = (report.get("compliance") or {}).get("overall_status")
    n = _replace_outcomes(conn, job_id, report)
    now = _now()
    conn.execute(
        """INSERT INTO submissions (job_id, twin_id, created_at, updated_at, municipality, source_format, source_ref,
               extraction_mode, ruleset_version, first_overall_status, overall_status, revisions, checked_rules, duration_s)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?,?)
           ON CONFLICT(job_id) DO UPDATE SET updated_at=excluded.updated_at, overall_status=excluded.overall_status,
               checked_rules=excluded.checked_rules""",
        (job_id, twin_id or job_id, now, now, pipe.get("municipality"), pipe.get("source_format"),
         _ref(pipe.get("source_pdf")), pipe.get("extraction_mode"), (report.get("ruleset") or {}).get("version"),
         status, status, n, duration_s))
    audit(conn, "analysis_completed", job_id, twin_id or job_id, None, {"overall_status": status, "checked_rules": n})


def record_edit(conn: sqlite3.Connection, job_id: str, report: dict[str, Any], reviewer: Optional[str],
                fields: list[str], note: Optional[str] = None) -> None:
    status = (report.get("compliance") or {}).get("overall_status")
    n = _replace_outcomes(conn, job_id, report)
    conn.execute("UPDATE submissions SET updated_at=?, overall_status=?, revisions=revisions+1, checked_rules=? WHERE job_id=?",
                 (_now(), status, n, job_id))
    audit(conn, "reviewer_edit", job_id, None, reviewer, {"fields": fields, "note": note, "overall_status": status})


def list_submissions(conn: sqlite3.Connection, limit: int = 100) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM submissions ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def list_audit(conn: sqlite3.Connection, job_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM audit_events WHERE job_id=? ORDER BY id", (job_id,)).fetchall()
    return [dict(r) for r in rows]
