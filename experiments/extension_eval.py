"""
Evidence for the extension layer (decision support, interchange, standards), computed on the
SAVED plans produced by experiments/run_all_variants.sh. No extraction is re-run and no backend
logic is modified.

For every (variant, plan) it checks:
  1. verdict invariance  - report['compliance'] is bit-identical before/after triage enrichment
  2. triage              - rule results per risk quadrant, near-threshold checks
  3. interchange         - exchange JSON validates; IFC4 export -> re-read preserves every
                           exported value (rel. tol 1e-9) and its confidence label
Outputs (experiments/results/fresh/):
  extension_triage.csv   extension_interchange.csv   extension_summary.json

Reviewer context is held as in compliance_eval.py: residential, development area A.

Usage:  python experiments/extension_eval.py [variant ...]      (default: pdf_hybrid dxf_hybrid)
"""
from __future__ import annotations

import copy
import csv
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from backend.app import hooks  # noqa: E402
from backend.compliance.engine import JsonFileRuleEngine  # noqa: E402
from backend.interchange import build_exchange_document, export_ifc, plan_fields, read_ifc_fields  # noqa: E402
from backend.schemas.normalized_plan import NormalizedPlan  # noqa: E402
from backend.standards.validate import validate_exchange  # noqa: E402

FRESH = REPO / "experiments/results/fresh"
VARIANTS = FRESH / "variants"


def load(path: Path) -> NormalizedPlan:
    p = NormalizedPlan.model_validate_json(path.read_text(encoding="utf-8"))
    p.metadata.setdefault("development_area", "A")
    p.metadata.setdefault("building_use", "residential")
    return NormalizedPlan.model_validate(p.model_dump(mode="json"))  # re-run metadata derivation


def report_for(plan: NormalizedPlan) -> dict:
    comp = JsonFileRuleEngine().evaluate_plan(plan, "BBMP")
    return {"pipeline": {"municipality": "BBMP", "source_format": "saved-plan", "extraction_mode": "replay"},
            "plan": plan.model_dump(mode="json"),
            "compliance": {"overall_status": comp.overall_status.value, "counts": comp.count_by_status(),
                           "rule_results": [json.loads(r.model_dump_json()) for r in comp.rule_results]}}


def main(variants: list[str]) -> None:
    tri_rows, io_rows = [], []
    invariant = True
    for v in variants:
        vdir = VARIANTS / v
        if not vdir.is_dir():
            print(f"skip {v}: {vdir} not found")
            continue
        for pj in sorted(vdir.glob("*.plan.json")):
            pid = pj.name.split(".")[0]
            rep = report_for(load(pj))
            before = copy.deepcopy(rep["compliance"])
            hooks.enrich_report(rep)
            same = rep["compliance"] == before
            invariant &= same
            t = rep["triage"]
            tri_rows.append({"variant": v, "plan": pid, "checked": t["checked_rules"], "needs_human": t["needs_human"],
                             **{k: n for k, n in t["counts"].items()}, "verdicts_unchanged": same,
                             "near_threshold": sum(1 for i in t["items"] if i["near_threshold"])})
            doc = build_exchange_document(rep, pid)
            errs = validate_exchange(doc)
            with tempfile.TemporaryDirectory() as d:
                back = read_ifc_fields(export_ifc(rep, pid, Path(d) / "x.ifc"))
            exported = ok = 0
            for f in plan_fields(rep["plan"]):
                if f["value"] is None or f["confidence"]["level"] in ("MISSING", "CONFLICTING"):
                    continue
                exported += 1
                b = back[f["path"]]
                good = b["confidence"] == f["confidence"]["level"]
                if isinstance(f["value"], (int, float)):
                    good &= b["value"] is not None and abs(b["value"] - f["value"]) <= 1e-9 * max(1.0, abs(f["value"]))
                else:
                    good &= b["value"] == f["value"]
                ok += bool(good)
            io_rows.append({"variant": v, "plan": pid, "schema_errors": len(errs), "fields_exported": exported,
                            "fields_round_tripped": ok})
    if not tri_rows:
        sys.exit("No saved plans found. Run experiments/run_all_variants.sh first.")
    FRESH.mkdir(parents=True, exist_ok=True)
    for name, rows in (("extension_triage.csv", tri_rows), ("extension_interchange.csv", io_rows)):
        with open(FRESH / name, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    summary = {
        "plans_variants": len(tri_rows),
        "verdicts_unchanged_everywhere": invariant,
        "exchange_schema_errors": sum(r["schema_errors"] for r in io_rows),
        "ifc_round_trip": {"exported": sum(r["fields_exported"] for r in io_rows),
                           "preserved": sum(r["fields_round_tripped"] for r in io_rows)},
        "by_variant": {v: {k: sum(r[k] for r in tri_rows if r["variant"] == v)
                           for k in ("checked", "needs_human", "Q1_AUTO_VERDICT", "Q2_CONFIRM_VERDICT",
                                     "Q3_LIGHT_REVIEW", "Q4_EXPERT_REVIEW", "near_threshold")}
                       for v in sorted({r["variant"] for r in tri_rows})},
        "policy": "risk-policy/0.1-proposed (clause consequence classes are unvalidated)",
    }
    (FRESH / "extension_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    if not invariant or summary["exchange_schema_errors"] or summary["ifc_round_trip"]["exported"] != summary["ifc_round_trip"]["preserved"]:
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:] or ["pdf_hybrid", "dxf_hybrid"])
