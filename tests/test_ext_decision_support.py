from __future__ import annotations

import copy

from backend.app import hooks
from backend.decision_support import Quadrant, build_triage, classify_result
from backend.schemas.enums import ConfidenceLevel
from tests.conftest import make_value_field
from tests.ext_helpers import make_report


def _res(status, field="setbacks.rear", observed=1.45, req="setbacks.rear >= 1.5 m"):
    return {"rule_id": "r", "status": status, "source_field": field, "required_value_description": req,
            "observed_value": {"value": observed, "confidence": {"level": "HIGH"}},
            "observed_values": [{"value": observed, "confidence": {"level": "HIGH"}}], "citation": "c"}


def test_not_applicable_is_not_triaged():
    assert classify_result({"status": "NOT_APPLICABLE", "rule_id": "x"}) is None


def test_reliable_far_from_threshold_low_consequence_is_q1():
    r = classify_result(_res("PASS", field="coverage", observed=40.0, req="coverage <= 60 %"))
    assert r["quadrant"] == Quadrant.Q1_AUTO_VERDICT.value and not r["near_threshold"]


def test_reliable_but_near_threshold_is_q2():
    # the paper's S8 case: 1.378 vs 1.50 is inside max(0.15, 5 %) tolerance
    r = classify_result(_res("FAIL", field="coverage", observed=59.0, req="coverage <= 60 %"))
    assert r["near_threshold"] and r["quadrant"] == Quadrant.Q2_CONFIRM_VERDICT.value


def test_high_consequence_clause_is_q2_even_when_margin_is_large():
    r = classify_result(_res("PASS", field="setbacks.front", observed=6.0, req="setbacks.front >= 3 m"))
    assert r["quadrant"] == Quadrant.Q2_CONFIRM_VERDICT.value


def test_unreliable_split_by_consequence():
    lo = classify_result(_res("REQUIRES_REVIEW", field="far", observed=1.0, req="far <= 2"))
    hi = classify_result(_res("CONFLICTING_EVIDENCE", field="road.width", observed=None, req="road.width >= 12 m"))
    assert lo["quadrant"] == Quadrant.Q3_LIGHT_REVIEW.value
    assert hi["quadrant"] == Quadrant.Q4_EXPERT_REVIEW.value


def test_unknown_field_is_treated_as_high_consequence():
    r = classify_result(_res("PASS", field="something.new", observed=9.0, req="something.new >= 1"))
    assert r["consequence"] == "high"


def test_queue_order_puts_expert_items_first_and_excludes_q1():
    rs = [_res("PASS", field="coverage", observed=40.0, req="coverage <= 60 %"),
          _res("FAIL", field="setbacks.rear"),
          _res("REQUIRES_REVIEW", field="road.width", req="road.width >= 12 m", observed=11.0)]
    for i, r in enumerate(rs):
        r["rule_id"] = f"r{i}"
    t = build_triage(rs)
    assert t["counts"]["Q1_AUTO_VERDICT"] == 1
    assert [q["quadrant"] for q in t["queue"]][0] == "Q4_EXPERT_REVIEW"
    assert all(q["quadrant"] != "Q1_AUTO_VERDICT" for q in t["queue"])
    assert t["needs_human"] == 2


def test_enrichment_never_changes_a_verdict(sample_normalized_plan):
    """The central safety property: triage annotates, it cannot alter compliance output."""
    sample_normalized_plan.setbacks.rear = make_value_field(1.45)
    sample_normalized_plan.setbacks.left = make_value_field(1.2, level=ConfidenceLevel.LOW)
    report = make_report(sample_normalized_plan)
    before = copy.deepcopy(report["compliance"])
    hooks.enrich_report(report)
    assert report["compliance"] == before
    status = {r["rule_id"]: r["status"] for r in report["compliance"]["rule_results"]}
    for it in report["triage"]["items"]:
        assert status[it["rule_id"]] == it["status"]
    assert report["triage"]["checked_rules"] == sum(1 for s in status.values() if s != "NOT_APPLICABLE")
