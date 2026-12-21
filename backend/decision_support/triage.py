"""Build a prioritised review queue from a finished compliance report."""
from __future__ import annotations

from typing import Any

from backend.decision_support.quadrants import POLICY_VERSION, Quadrant, classify_result

# Review order: expert items first, then verdicts needing confirmation.
_QUEUE_RANK = {
    Quadrant.Q4_EXPERT_REVIEW.value: 0,
    Quadrant.Q2_CONFIRM_VERDICT.value: 1,
    Quadrant.Q3_LIGHT_REVIEW.value: 2,
    Quadrant.Q1_AUTO_VERDICT.value: 3,
}


def build_triage(rule_results: list[dict[str, Any]]) -> dict[str, Any]:
    """Pure function over serialised RuleResult dicts. Never modifies its input
    and never changes any status: the triage record only *annotates* it."""
    items = [r for r in (classify_result(x) for x in rule_results) if r is not None]
    counts = {q.value: 0 for q in Quadrant}
    for it in items:
        counts[it["quadrant"]] += 1

    def sort_key(it: dict[str, Any]):
        m = it["margin"]["margin"] if it.get("margin") else float("inf")
        return (_QUEUE_RANK[it["quadrant"]], 0 if it["status"] == "FAIL" else 1, m, it["rule_id"] or "")

    queue = sorted((i for i in items if i["quadrant"] != Quadrant.Q1_AUTO_VERDICT.value), key=sort_key)
    groups: dict[tuple, dict[str, Any]] = {}
    for it in queue:  # one row per (field, quadrant, status): the reviewer looks at a value once
        g = groups.setdefault((it["field"], it["quadrant"], it["status"]), {
            "field": it["field"], "quadrant": it["quadrant"], "status": it["status"],
            "action": it["action"], "lowest_confidence": it["lowest_confidence"], "rule_ids": []})
        g["rule_ids"].append(it["rule_id"])
    n = len(items)
    return {
        "policy_version": POLICY_VERSION,
        "checked_rules": n,
        "counts": counts,
        "needs_human": n - counts[Quadrant.Q1_AUTO_VERDICT.value],
        "automation_share": round(counts[Quadrant.Q1_AUTO_VERDICT.value] / n, 4) if n else None,
        "queue": queue,
        "groups": list(groups.values()),
        "items": sorted(items, key=sort_key),
    }
