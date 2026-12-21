#!/usr/bin/env python3
"""Run Tier A/B CAD files (from dxf_triage.py) through the geometric site twin.

For each file: measure geometry, build a NormalizedPlan under two cross-check policies, evaluate with the
unmodified rule engine, append the state to a twin store, and run two scenarios (shift slack, +1 storey).

  python experiments/cad_twin_eval.py --triage triage.csv --dxf-dir site_plans --sample 8 --out cad_twin_out
  python experiments/cad_twin_eval.py --triage triage.csv --dxf-dir site_plans --all --no-slack --out cad_twin_out
"""
from __future__ import annotations

import argparse
import collections
import json
import logging
import os
import sys
import time

import csv

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
logging.getLogger("ezdxf").setLevel(logging.CRITICAL)

from backend.compliance.engine import JsonFileRuleEngine  # noqa: E402
from backend.mis.db import connect  # noqa: E402
from backend.twin import geometry as G  # noqa: E402
from backend.twin.store import append_state, get_history  # noqa: E402


def summarize(ev: dict) -> dict:
    c = ev["counts"]
    active = {k: v for k, v in c.items() if k != "NOT_APPLICABLE"}
    return {"overall": ev["overall"], "active_rules": sum(active.values()),
            "decided": c.get("PASS", 0) + c.get("FAIL", 0), "pass": c.get("PASS", 0), "fail": c.get("FAIL", 0),
            "conflict": c.get("CONFLICTING_EVIDENCE", 0), "review": c.get("REQUIRES_REVIEW", 0),
            "insufficient": c.get("INSUFFICIENT_DATA", 0)}


def flips(a: dict, b: dict) -> dict:
    out = {}
    for rid in set(a) | set(b):
        x, y = a.get(rid, "N/A"), b.get(rid, "N/A")
        if x != y:
            out[rid] = f"{x}->{y}"
    return out


def run_one(row, dxf_dir, engine, conn, do_slack: bool) -> dict:
    f = row["file"]
    rec: dict = {"file": f, "tier": row["tier"], "units": row["units_resolved"], "units_method": row["units_method"]}
    try:
        sg = G.load_site(os.path.join(dxf_dir, f), row["units_resolved"], row["units_method"],
                         row["units_confidence"], name=f)
    except Exception as exc:
        rec["error"] = f"load: {type(exc).__name__}: {exc}"
        return rec
    m = G.measure(sg)
    sides = G.classify_sides(sg.plot, sg.road)
    rec.update(plot_w=m["plot_w"], plot_d=m["plot_d"], plot_area=m["plot_area"], fp_w=m["fp_w"], fp_d=m["fp_d"],
               fp_area=m["fp_area"], coverage_geom=m["coverage_pct"], coverage_printed=sg.printed_coverage_pct,
               footprint_inside=m["inside"], sides_classified=sides is not None,
               setbacks_geom=m["setbacks"], printed_margins=sg.printed_margins, road_width=sg.printed_road_width,
               far_printed=sg.printed_far, section_dims=[round(x, 2) for x in sg.section_dims],
               floors=sg.floor_labels)
    pid = os.path.splitext(f)[0].replace(" ", "_")

    plan_s, notes_s = G.build_plan(sg, pid, cross_check="symmetric")
    plan_n, _ = G.build_plan(sg, pid, cross_check="none")
    plan_d, notes_d = G.build_plan(sg, pid, cross_check="directional")
    rec["height_consistent"] = notes_s.get("height_consistent")
    rec["cross_checks"] = notes_s["cross_checks"]
    ev_s, ev_n = G.evaluate(plan_s, engine), G.evaluate(plan_n, engine)
    rec["sym"], rec["geo_only"] = summarize(ev_s), summarize(ev_n)
    ev_d = G.evaluate(plan_d, engine)
    rec["directional"] = summarize(ev_d)
    rec["cross_checks_directional"] = notes_d["cross_checks"]
    rec["geo_only_fails"] = sorted(k for k, v in ev_n["rule_status"].items() if v == "FAIL")
    rec["sym_conflicts"] = sorted(k for k, v in ev_s["rule_status"].items() if v == "CONFLICTING_EVIDENCE")

    # twin store: baseline state, then the geometry-only state as a second version if it differs
    twin_id = "cad-" + pid
    for plan, ev, trig in ((plan_s, ev_s, "cad_geometry"), (plan_n, ev_n, "cad_geometry_unchecked")):
        report = {"plan": plan.model_dump(mode="json"), "pipeline": {"municipality": "BBMP"},
                  "compliance": {"overall_status": ev["overall"], "counts": ev["counts"],
                                 "rule_results": ev["results"]}}
        append_state(conn, twin_id, report, trig, actor="cad_twin_eval")
    rec["twin_versions"] = len(get_history(conn, twin_id))

    # scenarios use the geometry-only plan (printed labels would be stale after a geometric change)
    if m["fp_area"] is not None and m["inside"]:
        p1 = G.plan_with_extra_floor(plan_n, m["fp_area"], m["plot_area"])
        if p1 is not None:
            ev1 = G.evaluate(p1, engine)
            rec["plus_floor"] = {**summarize(ev1), "flips": flips(ev_n["rule_status"], ev1["rule_status"])}
        if do_slack and sides is not None:
            rec["slack_m"] = {d: G.slack(sg, d, engine, ev_n["rule_status"]) for d in ("front", "rear", "left", "right")}
    return rec


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--triage", required=True)
    ap.add_argument("--dxf-dir", required=True)
    ap.add_argument("--out", default="cad_twin_out")
    ap.add_argument("--sample", type=int, default=0, help="evenly spaced sample (by plot area) of Tier A/B files")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--no-slack", action="store_true")
    ap.add_argument("--budget", type=float, default=0, help="stop starting new files after N seconds (resumable)")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    with open(a.triage, newline="") as fh:
        allrows = list(csv.DictReader(fh))

    def area(r):
        try:
            return float(r["plot_area_m2"])
        except (ValueError, KeyError):
            return float("inf")

    g = sorted((r for r in allrows if r["tier"] in ("A", "B") and r["status"] == "ok"), key=area)
    if a.sample:
        idx = sorted({round(i * (len(g) - 1) / (a.sample - 1)) for i in range(a.sample)})
        g = [g[i] for i in idx]
    elif not a.all:
        ap.error("give --sample N or --all")
    out_jsonl = os.path.join(a.out, "cad_twin_results.jsonl")
    done = set()
    if os.path.exists(out_jsonl):
        done = {json.loads(l)["file"] for l in open(out_jsonl)}
    engine = JsonFileRuleEngine()
    db = os.path.join(a.out, "twin.db")
    t0, n = time.time(), 0
    with connect(db) as conn:
        for row in g:
            if row["file"] in done:
                continue
            if a.budget and time.time() - t0 > a.budget:
                break
            rec = run_one(row, a.dxf_dir, engine, conn, not a.no_slack)
            with open(out_jsonl, "a") as fh:
                fh.write(json.dumps(rec, default=str) + "\n")
            n += 1
    left = sum(1 for r in g if r["file"] not in done) - n
    print(f"processed {n} in {time.time()-t0:.0f}s; {max(left,0)} remaining")
    return 0


if __name__ == "__main__":
    sys.exit(main())
