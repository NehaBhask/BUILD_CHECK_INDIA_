"""Build a job report exactly the way analyze._finish_job shapes it, from a NormalizedPlan."""
from __future__ import annotations

import json

from backend.compliance.engine import JsonFileRuleEngine
from backend.schemas.normalized_plan import NormalizedPlan


def make_report(plan: NormalizedPlan, municipality: str = "BBMP") -> dict:
    plan.metadata.setdefault("development_area", "A")
    plan.metadata.setdefault("building_use", "residential")
    plan = NormalizedPlan.model_validate(plan.model_dump(mode="json"))  # re-run metadata derivation
    engine = JsonFileRuleEngine()
    comp = engine.evaluate_plan(plan, municipality)
    results = [json.loads(r.model_dump_json()) for r in comp.rule_results]
    return {
        "pipeline": {"municipality": municipality, "source_pdf": "x.pdf", "source_format": "pdf", "extraction_mode": "test"},
        "plan": plan.model_dump(mode="json"),
        "ruleset": {"active_rule_count": len(results), "version": "t"},
        "compliance": {"overall_status": comp.overall_status.value, "rule_results": results,
                       "counts": comp.count_by_status()},
    }
