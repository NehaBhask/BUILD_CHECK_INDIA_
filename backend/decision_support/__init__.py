"""Decision-support layer: risk-quadrant triage over deterministic engine output.

Read-only with respect to compliance: nothing here may alter a rule status.
"""
from backend.decision_support.quadrants import Quadrant, classify_result
from backend.decision_support.triage import build_triage

__all__ = ["Quadrant", "classify_result", "build_triage"]
