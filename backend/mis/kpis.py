"""Aggregate indicators for managers: what the system is doing and where humans are needed."""
from __future__ import annotations

import csv
import io
import sqlite3
from typing import Any

UNCERTAIN = ("REQUIRES_REVIEW", "CONFLICTING_EVIDENCE", "INSUFFICIENT_DATA")


def _rate(a: int, b: int):
    return round(a / b, 4) if b else None


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    q = lambda sql, *a: conn.execute(sql, a).fetchall()  # noqa: E731
    total = q("SELECT COUNT(*) c FROM submissions")[0]["c"]
    by_overall = {r["overall_status"]: r["c"] for r in q("SELECT overall_status, COUNT(*) c FROM submissions GROUP BY 1")}
    outcomes = {r["status"]: r["c"] for r in q("SELECT status, COUNT(*) c FROM rule_outcomes GROUP BY 1")}
    n_checks = sum(outcomes.values())
    decided = outcomes.get("PASS", 0) + outcomes.get("FAIL", 0)
    quadrants = {r["quadrant"]: r["c"] for r in q("SELECT quadrant, COUNT(*) c FROM rule_outcomes WHERE quadrant IS NOT NULL GROUP BY 1")}
    near = q("SELECT COUNT(*) c FROM rule_outcomes WHERE near_threshold=1")[0]["c"]
    conf: dict[str, dict[str, int]] = {}
    for r in q("SELECT field, level, COUNT(*) c FROM field_confidence GROUP BY 1,2"):
        conf.setdefault(r["field"], {})[r["level"]] = r["c"]
    failed = [dict(r) for r in q("""SELECT citation, field, COUNT(*) c FROM rule_outcomes
                                    WHERE status='FAIL' GROUP BY 1,2 ORDER BY c DESC LIMIT 10""")]
    rev = q("""SELECT COUNT(*) edited, SUM(CASE WHEN overall_status != first_overall_status THEN 1 ELSE 0 END) changed,
                      AVG(revisions) avg_rev FROM submissions WHERE revisions>0""")[0]
    dur = q("SELECT AVG(duration_s) a FROM submissions WHERE duration_s IS NOT NULL")[0]["a"]
    return {
        "submissions": total,
        "overall_status": by_overall,
        "checks": {"total_applicable": n_checks, "by_status": outcomes,
                   "decided_share": _rate(decided, n_checks),
                   "uncertain_share": _rate(sum(outcomes.get(s, 0) for s in UNCERTAIN), n_checks),
                   "review_share": _rate(outcomes.get("REQUIRES_REVIEW", 0) + outcomes.get("CONFLICTING_EVIDENCE", 0), n_checks)},
        "risk_quadrants": quadrants,
        "near_threshold_checks": near,
        "field_confidence": conf,
        "top_failed_clauses": failed,
        "revision_loop": {"edited_submissions": rev["edited"], "status_changed_after_edit": rev["changed"] or 0,
                          "mean_revisions": round(rev["avg_rev"], 2) if rev["avg_rev"] is not None else None},
        "mean_processing_s": round(dur, 2) if dur is not None else None,
    }


def export_csv(conn: sqlite3.Connection) -> str:
    rows = conn.execute("""SELECT s.job_id, s.twin_id, s.created_at, s.municipality, s.source_format, s.source_ref,
                                  s.overall_status AS plan_status, o.rule_id, o.field, o.status, o.quadrant,
                                  o.near_threshold, o.citation
                           FROM rule_outcomes o JOIN submissions s USING(job_id) ORDER BY s.created_at, o.rule_id""").fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["job_id", "twin_id", "created_at", "municipality", "source_format", "source_ref", "plan_status",
                "rule_id", "field", "status", "quadrant", "near_threshold", "citation"])
    for r in rows:
        w.writerow(list(r))
    return buf.getvalue()
