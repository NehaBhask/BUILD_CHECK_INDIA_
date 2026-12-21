"""
Risk quadrants for rule-level results.

Each non-NOT_APPLICABLE rule result is placed on two axes:

  * extraction reliability  - were all measurements behind the verdict
    trustworthy enough for the engine to issue PASS/FAIL?  (Derived from the
    engine's own status; this module never re-decides it.)
  * decision risk           - is a wrong verdict costly?  High when the observed
    value lies within measurement tolerance of the threshold (a "fragile"
    check, cf. paper Sect. 5, rear setback 1.378 vs 1.50 m) OR when the clause
    is in a high-consequence class (see CONSEQUENCE_CLASS).

                         decision risk LOW        decision risk HIGH
  reliable (PASS/FAIL)   Q1 auto-verdict          Q2 verdict + mandatory confirmation
  unreliable             Q3 lightweight review    Q4 expert review

CONSEQUENCE_CLASS is a *policy*, not a measurement. It is a first proposal and
must be confirmed by a domain expert before being reported as validated.
"""
from __future__ import annotations

import re
from enum import Enum
from typing import Any, Optional

POLICY_VERSION = "risk-policy/0.1-proposed"


class Quadrant(str, Enum):
    Q1_AUTO_VERDICT = "Q1_AUTO_VERDICT"
    Q2_CONFIRM_VERDICT = "Q2_CONFIRM_VERDICT"
    Q3_LIGHT_REVIEW = "Q3_LIGHT_REVIEW"
    Q4_EXPERT_REVIEW = "Q4_EXPERT_REVIEW"


QUADRANT_ACTION = {
    Quadrant.Q1_AUTO_VERDICT: "Accept verdict; include in periodic audit sample.",
    Quadrant.Q2_CONFIRM_VERDICT: "Verdict issued, but a reviewer must confirm the measurement against the drawing.",
    Quadrant.Q3_LIGHT_REVIEW: "Reviewer confirms or corrects the flagged value; low consequence.",
    Quadrant.Q4_EXPERT_REVIEW: "Mandatory expert review before any decision.",
}

# Proposed policy: clauses that govern access, light/ventilation, fire-fighting
# approach and building height are high consequence; density and
# plot-administration clauses are not. TO BE VALIDATED by a domain expert.
CONSEQUENCE_CLASS: dict[str, str] = {
    "setbacks.front": "high", "setbacks.rear": "high",
    "setbacks.left": "high", "setbacks.right": "high",
    "road.width": "high",
    "building_height_estimated": "high", "building_height_excluding_stilt": "high",
    "building.floor_count": "high",
    "coverage": "low", "far": "low",
    "plot.width": "low", "plot.depth": "low", "plot.area": "low",
}

RELIABLE = {"PASS", "FAIL"}
UNRELIABLE = {"REQUIRES_REVIEW", "CONFLICTING_EVIDENCE", "INSUFFICIENT_DATA"}

_REQ = re.compile(r"^([\w.]+)\s*(>=|<=|>|<|==)\s*(-?[0-9.]+)")


def scoring_tolerance(value: float) -> float:
    """Same tolerance the paper uses to score extraction: max(0.15, 5 % of |y|)."""
    return max(0.15, 0.05 * abs(value))


def threshold_margin(result: dict[str, Any]) -> Optional[dict[str, float]]:
    """|observed - threshold| for single-condition rules; None when not computable
    (composite any/all thresholds, missing or non-numeric values)."""
    m = _REQ.match(result.get("required_value_description") or "")
    obs = result.get("observed_value") or {}
    value = obs.get("value") if isinstance(obs, dict) else None
    if not m or not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    threshold = float(m.group(3))
    return {
        "observed": float(value),
        "threshold": threshold,
        "margin": round(abs(float(value) - threshold), 4),
        "tolerance": round(scoring_tolerance(float(value)), 4),
    }


def _lowest_confidence(result: dict[str, Any]) -> Optional[str]:
    order = ["MISSING", "CONFLICTING", "LOW", "MEDIUM", "HIGH"]
    levels = []
    for vf in result.get("observed_values") or []:
        lvl = ((vf or {}).get("confidence") or {}).get("level")
        if lvl:
            levels.append(str(lvl).upper())
    return min(levels, key=lambda x: order.index(x) if x in order else -1) if levels else None


def classify_result(result: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Return the triage record for one serialised RuleResult, or None for NOT_APPLICABLE."""
    status = str(result.get("status", ""))
    if status == "NOT_APPLICABLE":
        return None
    field = result.get("source_field") or ""
    reliable = status in RELIABLE
    margin = threshold_margin(result) if status != "INSUFFICIENT_DATA" else None
    near = bool(margin and margin["margin"] < margin["tolerance"])
    consequence = CONSEQUENCE_CLASS.get(field, "high")  # unknown fields: be conservative
    high_risk = near or consequence == "high"
    if reliable:
        q = Quadrant.Q2_CONFIRM_VERDICT if high_risk else Quadrant.Q1_AUTO_VERDICT
    else:
        q = Quadrant.Q4_EXPERT_REVIEW if high_risk else Quadrant.Q3_LIGHT_REVIEW
    reasons = []
    if near:
        reasons.append("value within measurement tolerance of the threshold")
    if consequence == "high":
        reasons.append(f"high-consequence clause class ({field or 'unclassified'})")
    return {
        "rule_id": result.get("rule_id"),
        "field": field,
        "status": status,
        "quadrant": q.value,
        "action": QUADRANT_ACTION[q],
        "reliable": reliable,
        "near_threshold": near,
        "consequence": consequence,
        "margin": margin,
        "lowest_confidence": _lowest_confidence(result),
        "citation": result.get("citation"),
        "requirement": result.get("required_value_description"),
        "risk_reasons": reasons,
    }
