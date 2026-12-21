"""
Extension endpoints (all under /api). Read-only with respect to verdicts.

  GET  /jobs/{id}/triage                 risk-quadrant review queue
  GET  /jobs/{id}/export.json|ifc|bcf    product-data interchange
  GET  /jobs/{id}/audit                  audit trail for a job
  GET  /standards/field-map              rule-field -> IFC property mapping
  GET  /mis/summary | /mis/submissions | /mis/export.csv
  GET  /twins | /twins/{id} | /twins/{id}/diff | /twins/{id}/export.ifc
  POST /twins/{id}/whatif                evaluate hypothetical edits (not persisted)
  POST /twins/{id}/attach/{job_id}       register a re-submitted drawing as the next twin version
"""
from __future__ import annotations

import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel

from backend.app.routes import analyze as _analyze
from backend.decision_support import build_triage
from backend.interchange import build_exchange_document, export_bcf
from backend.interchange.ifc_export import export_ifc_bytes
from backend.mis import connect, export_csv, list_submissions, summary
from backend.mis.store import audit, list_audit
from backend.standards import FIELD_STANDARD_MAP, STANDARD_MAP_VERSION
from backend.standards.validate import validate_exchange
from backend.twin import append_state, diff_states, get_history, get_state, list_twins, what_if

router = APIRouter(prefix="/api", tags=["extensions"])


def _report(job_id: str) -> dict[str, Any]:
    _analyze._refresh(job_id)
    with _analyze._JOBS_LOCK:
        job = _analyze._JOBS.get(job_id)
        if not job or job.get("status") != "done" or not job.get("result"):
            raise HTTPException(status_code=404, detail="Completed job not found.")
        return job["result"]


def _twin_id_for(job_id: str) -> str:
    with connect() as conn:
        row = conn.execute("SELECT twin_id FROM submissions WHERE job_id=?", (job_id,)).fetchone()
    return row["twin_id"] if row else job_id


# ---- decision support ----------------------------------------------------
@router.get("/jobs/{job_id}/triage")
def job_triage(job_id: str) -> dict[str, Any]:
    report = _report(job_id)
    return report.get("triage") or build_triage(report["compliance"]["rule_results"])


# ---- interchange ---------------------------------------------------------
@router.get("/jobs/{job_id}/export.json")
def export_json(job_id: str) -> dict[str, Any]:
    report = _report(job_id)
    doc = build_exchange_document(report, job_id, twin={"twin_id": _twin_id_for(job_id)})
    errors = validate_exchange(doc)
    if errors:  # a schema violation is a server bug, never silently shipped
        raise HTTPException(status_code=500, detail={"exchange_schema_errors": errors[:10]})
    return doc


@router.get("/jobs/{job_id}/export.ifc")
def export_ifc_route(job_id: str) -> Response:
    data = export_ifc_bytes(_report(job_id), job_id)
    return Response(content=data, media_type="application/x-step",
                    headers={"Content-Disposition": f"attachment; filename=buildcheck_{job_id}.ifc"})


@router.get("/jobs/{job_id}/export.bcf")
def export_bcf_route(job_id: str) -> Response:
    report = _report(job_id)
    if "triage" not in report:
        report = {**report, "triage": build_triage(report["compliance"]["rule_results"])}
    return Response(content=export_bcf(report, job_id), media_type="application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename=buildcheck_{job_id}.bcfzip"})


@router.get("/standards/field-map")
def field_map() -> dict[str, Any]:
    return {"version": STANDARD_MAP_VERSION, "fields": FIELD_STANDARD_MAP}


# ---- MIS -----------------------------------------------------------------
@router.get("/mis/summary")
def mis_summary() -> dict[str, Any]:
    with connect() as conn:
        return summary(conn)


@router.get("/mis/submissions")
def mis_submissions(limit: int = Query(100, ge=1, le=1000)) -> dict[str, Any]:
    with connect() as conn:
        return {"submissions": list_submissions(conn, limit)}


@router.get("/mis/export.csv")
def mis_csv() -> Response:
    with connect() as conn:
        text = export_csv(conn)
    return Response(content=text, media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=buildcheck_mis.csv"})


@router.get("/jobs/{job_id}/audit")
def job_audit(job_id: str) -> dict[str, Any]:
    with connect() as conn:
        return {"job_id": job_id, "events": list_audit(conn, job_id)}


# ---- site twin -----------------------------------------------------------
class WhatIfRequest(BaseModel):
    updates: dict[str, dict[str, Any]]
    version: Optional[int] = None


class AttachRequest(BaseModel):
    actor: Optional[str] = None
    note: Optional[str] = None


def _state_or_404(conn, twin_id: str, version: Optional[int] = None) -> dict[str, Any]:
    st = get_state(conn, twin_id, version)
    if st is None:
        raise HTTPException(status_code=404, detail="Twin or version not found.")
    return st


@router.get("/twins")
def twins() -> dict[str, Any]:
    with connect() as conn:
        return {"twins": list_twins(conn)}


@router.get("/twins/{twin_id}")
def twin_history(twin_id: str) -> dict[str, Any]:
    with connect() as conn:
        hist = get_history(conn, twin_id)
    if not hist:
        raise HTTPException(status_code=404, detail="Twin not found.")
    return {"twin_id": twin_id, "versions": hist}


@router.get("/twins/{twin_id}/diff")
def twin_diff(twin_id: str, from_version: int = Query(..., alias="from"), to_version: Optional[int] = Query(None, alias="to")) -> dict[str, Any]:
    with connect() as conn:
        a = _state_or_404(conn, twin_id, from_version)
        b = _state_or_404(conn, twin_id, to_version)
    return diff_states(a, b)


@router.post("/twins/{twin_id}/whatif")
def twin_whatif(twin_id: str, body: WhatIfRequest) -> dict[str, Any]:
    with connect() as conn:
        state = _state_or_404(conn, twin_id, body.version)
    try:
        return what_if(state, body.updates, _analyze._set_plan_value)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/twins/{twin_id}/attach/{job_id}")
def twin_attach(twin_id: str, job_id: str, body: AttachRequest) -> dict[str, Any]:
    report = _report(job_id)
    with connect() as conn:
        if get_state(conn, twin_id) is None:
            raise HTTPException(status_code=404, detail="Twin not found.")
        res = append_state(conn, twin_id, report, trigger="resubmission", actor=body.actor, note=body.note, job_id=job_id)
        conn.execute("UPDATE submissions SET twin_id=? WHERE job_id=?", (twin_id, job_id))
        audit(conn, "twin_attach", job_id, twin_id, body.actor, {"version": res["version"], "created": res["created"]})
    return res


@router.get("/twins/{twin_id}/export.ifc")
def twin_ifc(twin_id: str, version: Optional[int] = None) -> Response:
    with connect() as conn:
        st = _state_or_404(conn, twin_id, version)
    counts: dict[str, int] = {}
    for s in st["rule_status"].values():
        counts[s] = counts.get(s, 0) + 1
    pseudo = {"plan": st["plan"], "compliance": {"overall_status": st["overall_status"], "counts": counts, "rule_results": []},
              "triage": {"counts": st["triage_counts"]}}
    data = export_ifc_bytes(pseudo, f"{twin_id}-v{st['version']}")
    return Response(content=data, media_type="application/x-step",
                    headers={"Content-Disposition": f"attachment; filename=twin_{twin_id}_v{st['version']}.ifc"})
