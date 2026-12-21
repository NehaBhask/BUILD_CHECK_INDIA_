from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from backend.interchange.exchange_json import plan_fields
from backend.mis.store import audit


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def content_hash(plan: dict[str, Any]) -> str:
    """Hash of what the engine can see: value + confidence level per allow-listed field."""
    canon = [(f["path"], f["value"], f["confidence"]["level"]) for f in plan_fields(plan)]
    return hashlib.sha256(json.dumps(canon, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _rule_status(report: dict[str, Any]) -> dict[str, str]:
    return {r["rule_id"]: r["status"] for r in (report.get("compliance") or {}).get("rule_results", [])
            if r.get("status") != "NOT_APPLICABLE"}


def append_state(conn: sqlite3.Connection, twin_id: str, report: dict[str, Any], trigger: str,
                 actor: Optional[str] = None, note: Optional[str] = None, job_id: Optional[str] = None) -> dict[str, Any]:
    """Append a new version unless the engine-visible content is identical to the latest one."""
    plan = report.get("plan") or {}
    h = content_hash(plan)
    last = conn.execute("SELECT version, content_hash FROM twin_states WHERE twin_id=? ORDER BY version DESC LIMIT 1",
                        (twin_id,)).fetchone()
    if last and last["content_hash"] == h:
        return {"twin_id": twin_id, "version": last["version"], "created": False}
    version = (last["version"] + 1) if last else 1
    comp = report.get("compliance") or {}
    conn.execute(
        """INSERT INTO twin_states (twin_id, version, ts, trigger, actor, note, job_id, content_hash, overall_status,
               rule_status, triage_counts, municipality, plan_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (twin_id, version, _now(), trigger, actor, note, job_id, h, comp.get("overall_status"),
         json.dumps(_rule_status(report)), json.dumps((report.get("triage") or {}).get("counts") or {}),
         (report.get("pipeline") or {}).get("municipality"), json.dumps(plan)))
    audit(conn, "twin_state_added", job_id, twin_id, actor, {"version": version, "trigger": trigger})
    return {"twin_id": twin_id, "version": version, "created": True}


def _row_to_state(r: sqlite3.Row, with_plan: bool = False) -> dict[str, Any]:
    d = {k: r[k] for k in ("twin_id", "version", "ts", "trigger", "actor", "note", "job_id", "content_hash",
                           "overall_status", "municipality")}
    d["triage_counts"] = json.loads(r["triage_counts"] or "{}")
    if with_plan:
        d["plan"] = json.loads(r["plan_json"])
        d["rule_status"] = json.loads(r["rule_status"] or "{}")
    return d


def get_history(conn: sqlite3.Connection, twin_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM twin_states WHERE twin_id=? ORDER BY version", (twin_id,)).fetchall()
    out = []
    for r in rows:
        s = _row_to_state(r)
        s["rule_counts"] = {}
        for st in json.loads(r["rule_status"] or "{}").values():
            s["rule_counts"][st] = s["rule_counts"].get(st, 0) + 1
        out.append(s)
    return out


def get_state(conn: sqlite3.Connection, twin_id: str, version: Optional[int] = None) -> Optional[dict[str, Any]]:
    if version is None:
        r = conn.execute("SELECT * FROM twin_states WHERE twin_id=? ORDER BY version DESC LIMIT 1", (twin_id,)).fetchone()
    else:
        r = conn.execute("SELECT * FROM twin_states WHERE twin_id=? AND version=?", (twin_id, version)).fetchone()
    return _row_to_state(r, with_plan=True) if r else None


def list_twins(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("""SELECT t.twin_id, COUNT(*) versions, MIN(t.ts) first_ts, MAX(t.ts) last_ts,
                                  (SELECT overall_status FROM twin_states x WHERE x.twin_id=t.twin_id ORDER BY version DESC LIMIT 1) latest_status,
                                  (SELECT overall_status FROM twin_states x WHERE x.twin_id=t.twin_id ORDER BY version ASC LIMIT 1) first_status
                           FROM twin_states t GROUP BY t.twin_id ORDER BY last_ts DESC""").fetchall()
    return [dict(r) for r in rows]


_CERTAIN = {"PASS", "FAIL"}


def diff_states(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Difference between two states returned by get_state()."""
    fa = {f["path"]: f for f in plan_fields(a["plan"])}
    fb = {f["path"]: f for f in plan_fields(b["plan"])}
    fields = []
    for path in fa:
        va, vb = fa[path]["value"], fb[path]["value"]
        la, lb = fa[path]["confidence"]["level"], fb[path]["confidence"]["level"]
        if va != vb or la != lb:
            delta = round(vb - va, 4) if isinstance(va, (int, float)) and isinstance(vb, (int, float)) else None
            fields.append({"path": path, "from": {"value": va, "level": la}, "to": {"value": vb, "level": lb}, "delta": delta})
    ra, rb = a["rule_status"], b["rule_status"]
    rules = [{"rule_id": rid, "from": ra.get(rid, "NOT_APPLICABLE"), "to": rb.get(rid, "NOT_APPLICABLE")}
             for rid in sorted(set(ra) | set(rb)) if ra.get(rid) != rb.get(rid)]
    return {
        "from_version": a["version"], "to_version": b["version"],
        "overall": {"from": a["overall_status"], "to": b["overall_status"]},
        "fields": fields,
        "rules": rules,
        "summary": {
            "fields_changed": len(fields),
            "rules_changed": len(rules),
            "became_decidable": sum(1 for r in rules if r["from"] not in _CERTAIN and r["to"] in _CERTAIN),
            "became_uncertain": sum(1 for r in rules if r["from"] in _CERTAIN and r["to"] not in _CERTAIN),
            "pass_to_fail": sum(1 for r in rules if r["from"] == "PASS" and r["to"] == "FAIL"),
            "fail_to_pass": sum(1 for r in rules if r["from"] == "FAIL" and r["to"] == "PASS"),
        },
    }


def what_if(state: dict[str, Any], updates: dict[str, dict[str, Any]], apply_fn: Callable[[Any, str, dict[str, Any]], None],
            municipality: Optional[str] = None) -> dict[str, Any]:
    """Evaluate hypothetical edits on a copy of a state. Nothing is persisted.

    `apply_fn(plan, field, payload)` is the same setter the reviewer-edit endpoint uses,
    injected so the scenario obeys exactly the same validation as a real edit."""
    from backend.compliance.engine import JsonFileRuleEngine
    from backend.decision_support import build_triage
    from backend.schemas.normalized_plan import NormalizedPlan

    plan = NormalizedPlan.model_validate(copy.deepcopy(state["plan"]))
    for field, payload in updates.items():
        apply_fn(plan, field, payload)
    comp = JsonFileRuleEngine().evaluate_plan(plan, municipality or state["municipality"])
    results = [json.loads(r.model_dump_json()) for r in comp.rule_results]
    triage = build_triage(results)
    scenario = {"plan": plan.model_dump(mode="json"), "version": None, "overall_status": comp.overall_status.value,
                "rule_status": {r["rule_id"]: r["status"] for r in results if r["status"] != "NOT_APPLICABLE"}}
    base = dict(state)
    return {"baseline_version": state["version"], "applied": updates,
            "overall_status": comp.overall_status.value, "counts": comp.count_by_status(),
            "triage_counts": triage["counts"], "diff": diff_states(base, {**scenario, "version": "what-if"}),
            "persisted": False}
