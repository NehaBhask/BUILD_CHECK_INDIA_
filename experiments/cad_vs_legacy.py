#!/usr/bin/env python3
"""Compare the repository's existing DXF extraction path with the geometric twin on the same CAD files.

For each file the legacy path (DXFHybridExtractor -> build_normalized_plan) and the geometric path
(backend/twin/geometry.py, geometry-only policy) are evaluated by the SAME unmodified rule engine with the SAME
reviewer context. Neither is scored against human ground truth (none exists for these files); the proxy is the
sheet's own printed Auto-DCR values, which come from the same drawing software, so agreement is a consistency
check, not accuracy.

  python experiments/cad_vs_legacy.py --triage triage.csv --dxf-dir site_plans --files-from cad_twin_out/cad_twin_results.jsonl
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import warnings
from pathlib import Path

import csv

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
warnings.filterwarnings("ignore")
logging.disable(logging.CRITICAL)

from backend.compliance.engine import JsonFileRuleEngine  # noqa: E402
from backend.cv_extraction.dxf_extractor import DXFHybridExtractor  # noqa: E402
from backend.schemas.enums import ConfidenceLevel  # noqa: E402
from backend.schemas.evidence import Confidence, ValueField  # noqa: E402
from backend.spatial_reasoning.pipeline import build_normalized_plan  # noqa: E402
from backend.twin import geometry as G  # noqa: E402

FIELDS = {"plot.width": lambda p: p.plot.width, "plot.depth": lambda p: p.plot.depth,
          "plot.area": lambda p: p.plot.area, "building.width": lambda p: p.building.width,
          "building.depth": lambda p: p.building.depth, "building.footprint_area": lambda p: p.building.footprint_area,
          "road.width": lambda p: p.road.width, "setbacks.front": lambda p: p.setbacks.front,
          "setbacks.rear": lambda p: p.setbacks.rear, "setbacks.left": lambda p: p.setbacks.left,
          "setbacks.right": lambda p: p.setbacks.right, "coverage": lambda p: p.coverage, "far": lambda p: p.far}


def with_context(plan):
    p = plan.model_copy(deep=True)
    for attr, val in (("building_use", "residential"), ("development_area", "A")):
        setattr(p, attr, ValueField[str](value=val, confidence=Confidence(
            level=ConfidenceLevel.HIGH, reason="experimental control (both arms)"), source="experiment_context"))
    return p


def field_table(plan) -> dict:
    out = {}
    for k, fn in FIELDS.items():
        vf = fn(plan)
        out[k] = None if vf is None else {"v": None if vf.value is None else round(float(vf.value), 3),
                                          "lvl": vf.confidence.level.value}
    return out


def counts(plan, engine) -> dict:
    ev = G.evaluate(plan, engine)
    c = ev["counts"]
    return {"overall": ev["overall"], "active": sum(v for k, v in c.items() if k != "NOT_APPLICABLE"),
            "decided": c.get("PASS", 0) + c.get("FAIL", 0), "pass": c.get("PASS", 0), "fail": c.get("FAIL", 0),
            "conflict": c.get("CONFLICTING_EVIDENCE", 0), "review": c.get("REQUIRES_REVIEW", 0),
            "insufficient": c.get("INSUFFICIENT_DATA", 0)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--triage", required=True)
    ap.add_argument("--dxf-dir", required=True)
    ap.add_argument("--files-from", required=True, help="cad_twin_results.jsonl (selects usable files)")
    ap.add_argument("--only", default="", help="comma list of file names to restrict to")
    ap.add_argument("--out", default="cad_vs_legacy.jsonl")
    ap.add_argument("--budget", type=float, default=200)
    a = ap.parse_args()
    with open(a.triage, newline="") as fh:
        tri = {r["file"]: r for r in csv.DictReader(fh)}
    sel = [json.loads(l) for l in open(a.files_from)]
    if a.only:  # explicit file list: no usability filter, so unusable plans can be compared too
        keep = set(a.only.split(","))
        sel = [r for r in sel if r["file"] in keep and not r.get("error")]
    else:
        sel = [r for r in sel if not r.get("error") and r.get("footprint_inside") and r.get("sides_classified")]
    done = {json.loads(l)["file"] for l in open(a.out)} if os.path.exists(a.out) else set()
    engine = JsonFileRuleEngine()
    t0, n = time.time(), 0
    for r in sel:
        f = r["file"]
        if f in done:
            continue
        if time.time() - t0 > a.budget:
            break
        rec = {"file": f, "tier": r["tier"]}
        try:
            ex = DXFHybridExtractor().extract(Path(a.dxf_dir) / f, "x")
            old = with_context(build_normalized_plan(ex, "legacy"))
            rec["legacy_fields"], rec["legacy"] = field_table(old), counts(old, engine)
        except Exception as exc:
            rec["legacy_error"] = f"{type(exc).__name__}: {str(exc)[:100]}"
        t = tri[f]
        sg = G.load_site(str(Path(a.dxf_dir) / f), t["units_resolved"], t["units_method"], t["units_confidence"], name=f)
        new, _ = G.build_plan(sg, "geo", cross_check="none")
        rec["geo_fields"], rec["geo"] = field_table(new), counts(new, engine)
        rec["printed"] = {"plot.area": float(t["plot_area_printed_m2"]) if t["plot_area_printed_m2"] else None, "road.width": sg.printed_road_width,
                          "coverage": sg.printed_coverage_pct, "far": sg.printed_far,
                          "setbacks.front": sg.printed_margins.get("front"),
                          "setbacks.rear": sg.printed_margins.get("rear")}
        with open(a.out, "a") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
        n += 1
    print(f"processed {n} in {time.time()-t0:.0f}s; {len([r for r in sel if r['file'] not in done]) - n} remaining")
    return 0


if __name__ == "__main__":
    sys.exit(main())
