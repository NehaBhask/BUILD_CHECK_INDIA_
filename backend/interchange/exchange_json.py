"""Versioned, schema-validated JSON exchange document for one job."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from backend.rase.schema import FIELD_PATHS
from backend.standards.field_map import STANDARD_MAP_VERSION, standard_for

SCHEMA_VERSION = "buildcheck-exchange/1.0"


def plan_fields(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a serialised NormalizedPlan into one record per allow-listed field.
    Fields absent from the plan are emitted as MISSING (never omitted silently)."""
    out: list[dict[str, Any]] = []
    for path, attrs in FIELD_PATHS.items():
        obj: Any = plan
        for a in attrs:
            obj = obj.get(a) if isinstance(obj, dict) else None
            if obj is None:
                break
        vf = obj if isinstance(obj, dict) else None
        if vf is None:
            vf = {"value": None, "confidence": {"level": "MISSING", "score": None,
                                                "reason": "Field not present in plan."}}
        conf = vf.get("confidence") or {}
        norm = vf.get("normalized_value") or {}
        std = standard_for(path)
        out.append({
            "path": path,
            "value": vf.get("value"),
            "unit": norm.get("unit") if isinstance(norm, dict) else None,
            "confidence": {"level": str(conf.get("level", "MISSING")),
                           "score": conf.get("score"), "reason": conf.get("reason")},
            "source": vf.get("source"),
            "standard": ({k: std[k] for k in ("kind", "ifc_entity", "pset", "property")} if std else None),
        })
    return out


def build_exchange_document(report: dict[str, Any], job_id: str, twin: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    compliance = report.get("compliance") or {}
    return {
        "schema_version": SCHEMA_VERSION,
        "standard_map_version": STANDARD_MAP_VERSION,
        "job_id": job_id,
        "twin": twin,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pipeline": dict(report.get("pipeline") or {}),
        "ruleset": report.get("ruleset"),
        "fields": plan_fields(report.get("plan") or {}),
        "compliance": {
            "overall_status": compliance.get("overall_status"),
            "counts": compliance.get("counts"),
            "rule_results": [
                {k: r.get(k) for k in ("rule_id", "status", "source_field", "required_value_description",
                                       "explanation", "citation", "source_page")}
                for r in compliance.get("rule_results", []) if r.get("status") != "NOT_APPLICABLE"
            ],
        },
        "triage": report.get("triage"),
    }
