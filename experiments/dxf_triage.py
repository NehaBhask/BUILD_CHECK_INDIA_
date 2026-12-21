#!/usr/bin/env python3
"""
dxf_triage.py -- decide which CAD (DXF) files are usable for a site digital twin
and for building a held-out evaluation set.

For every DXF it records: parse health, declared vs. *calibrated* drawing units,
whether a closed plot polygon exists, whether the printed Auto-DCR values
(plot area, margins, road width, coverage, FAR, section heights) are present,
and assigns a usability tier:

  A  geometry-ready AND enough printed values to derive ground truth
  B  geometry usable (plot polygon + plausible units) but some fields missing
  C  parses, but geometry or units cannot be trusted (heuristic extraction only)
  D  unusable (parse error, empty, timeout, too large)
  S  survey-style drawing (points/contours): candidate "as-built" evidence

The run is resumable: results are appended to <out>/triage.jsonl, finished files
are skipped on the next call, and a time budget stops the loop cleanly.

Usage:
  python dxf_triage.py site_plans/ --out triage_out --budget 150 --timeout 100
  python dxf_triage.py site_plans/ --out triage_out --retry-status timeout --timeout 240
  python dxf_triage.py site_plans/ --out triage_out --report-only

Only file names and numbers are stored (no drawing text), so the outputs do not
carry applicant or property identifiers beyond the file name.
"""
from __future__ import annotations

import argparse
import collections
import csv
import gc
import glob
import json
import logging
import math
import os
import re
import signal
import statistics
import sys
import time

import ezdxf
from ezdxf import recover
from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize, unary_union

logging.getLogger("ezdxf").setLevel(logging.CRITICAL)

REV = 3  # bump when extraction logic changes; --retry-tier re-runs records with an older REV

INSUNITS = {0: "unitless", 1: "in", 2: "ft", 3: "mi", 4: "mm", 5: "cm", 6: "m"}
UNIT_TO_M = {"m": 1.0, "mm": 0.001, "cm": 0.01, "in": 0.0254, "ft": 0.3048}
SQFT_TO_SQM = 0.09290304

# layer roles (upper-case). Exact Auto-DCR names win over name heuristics.
EXACT_ROLE = {
    "_PLOT": "plot", "DCR_SPLOT": "plot", "_NETPLOT": "netplot",
    "_BUILDING": "building", "DCR_BLD": "building",
    "_PROPWORK": "propwork", "DCR_PWORK": "propwork",
    "_MAINROAD": "road", "DCR_MROAD": "road",
    "DCR_MARGIN": "margin",
    "DCR_SECTION": "section",
    "_FLOORINSECTION": "secfloor", "DCR_SECFLR": "secfloor",
}
SURVEY_LAYERS = {"CONTOURS", "CONTOUR", "CO_ORDS", "PT_ID", "CODE", "COMPOUND WALL", "STRUCTURE", "BLACK TOP"}

MARGIN_RX = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(front|rear|side\s*1|side\s*2)\s*margin", re.I)
ROAD_RX = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*m\.?\s*wide\s*road", re.I)


class FileTimeout(Exception):
    pass


def _alarm(_sig, _frm):
    raise FileTimeout()


def role_of(layer: str) -> str | None:
    u = layer.upper()
    if u in EXACT_ROLE:
        return EXACT_ROLE[u]
    if "NETPLOT" in u:
        return None
    if "PLOT" in u or "BOUNDARY" in u:
        return "plot_h"
    if "BUILDING" in u or "BLDG" in u or "FOOTPRINT" in u:
        return "building_h"
    return None


def num(s) -> float | None:
    try:
        return float(str(s).replace(",", "").strip())
    except ValueError:
        return None


def entity_polygons(ents) -> list[Polygon]:
    polys, lines = [], []
    for e in ents:
        t = e.dxftype()
        try:
            if t == "LWPOLYLINE":
                pts = [(p[0], p[1]) for p in e.get_points("xy")]
                closed = e.closed or (len(pts) > 2 and math.dist(pts[0], pts[-1]) < 1e-6)
            elif t == "POLYLINE":
                pts = [(v.x, v.y) for v in e.points()]
                closed = e.is_closed or (len(pts) > 2 and math.dist(pts[0], pts[-1]) < 1e-6)
            elif t == "LINE":
                lines.append(LineString([tuple(e.dxf.start)[:2], tuple(e.dxf.end)[:2]]))
                continue
            else:
                continue
        except Exception:
            continue
        if closed and len(pts) >= 3:
            p = Polygon(pts)
            if not p.is_valid:
                p = p.buffer(0)
            if p.area > 0:
                polys.append(p)
        elif len(pts) >= 2:
            lines.append(LineString(pts))
    if not polys and lines:
        try:
            polys = [p for p in polygonize(unary_union(lines)) if p.area > 0]
        except Exception:
            polys = []
    return [p for p in polys if p.geom_type == "Polygon"]


def text_of(e) -> str:
    try:
        return e.dxf.text if e.dxftype() == "TEXT" else e.plain_text()
    except Exception:
        return ""


def resolve_units(area_draw: float | None, bbox_w: float | None, bbox_h: float | None,
                  printed_m2: float | None, declared: str | None):
    """Return (unit, method, rel_err, candidates, confidence)."""
    if not area_draw:
        return None, "no_plot_polygon", None, [], "none"
    if printed_m2:
        # Auto-DCR prints metric values (margins, road width), so read the printed area as m^2 first.
        # The sq.ft reading is only a fallback: it is numerically identical to m^2 under ft, so it
        # cannot be told apart when the metric reading already fits.
        for label, target in (("printed_area", printed_m2), ("printed_area_sqft", printed_m2 * SQFT_TO_SQM)):
            best = None
            for name, u in UNIT_TO_M.items():
                err = abs(area_draw * u * u - target) / target
                if best is None or err < best[1]:
                    best = (name, err)
            if best and best[1] <= 0.03:
                return best[0], label, round(best[1], 4), [best[0]], "high"
    plaus = []
    for name, u in UNIT_TO_M.items():
        a = area_draw * u * u
        w, h = (bbox_w or 0) * u, (bbox_h or 0) * u
        if 25 <= a <= 6000 and 3 <= min(w, h) and max(w, h) <= 150:
            plaus.append(name)
    if len(plaus) == 1:
        return plaus[0], "plausibility_unique", None, plaus, "medium"
    if declared in plaus:
        return declared, "plausibility_declared_among_%d" % len(plaus), None, plaus, "low"
    return None, "ambiguous" if plaus else "implausible", None, plaus, "none"


def triage_file(path: str, max_mb: float) -> dict:
    name = os.path.basename(path)
    size_mb = os.path.getsize(path) / 1e6
    rec: dict = {"file": name, "size_mb": round(size_mb, 2), "status": "ok", "error": ""}
    if size_mb > max_mb:
        rec.update(status="too_large", tier="D", reasons=["file larger than --max-mb"])
        return rec

    t0 = time.time()
    recovered = False
    try:
        try:
            doc = ezdxf.readfile(path)
        except (ezdxf.DXFStructureError, UnicodeDecodeError):
            doc, _aud = recover.readfile(path)
            recovered = True
    except FileTimeout:
        raise
    except Exception as exc:  # parse failure
        rec.update(status="parse_error", error=type(exc).__name__ + ": " + str(exc)[:120], tier="D",
                   reasons=["could not parse"])
        return rec
    rec["parse_s"] = round(time.time() - t0, 1)
    rec["recovered"] = recovered
    rec["acadver"] = doc.dxfversion
    ins = doc.header.get("$INSUNITS", 0)
    declared = INSUNITS.get(ins, str(ins))
    rec["insunits_declared"] = declared

    layers = [l.dxf.name for l in doc.layers]
    up = {l.upper() for l in layers}
    rec["n_layers"] = len(layers)
    dcr_n = sum(1 for l in up if l.startswith("DCR_"))
    rec["dcr_layer_count"] = dcr_n
    rec["has_dcr"] = dcr_n >= 5
    rec["survey_layer_hits"] = len(up & SURVEY_LAYERS)

    msp = doc.modelspace()
    counts: collections.Counter = collections.Counter()
    by_role: dict[str, list] = collections.defaultdict(list)
    texts: dict[str, list[str]] = collections.defaultdict(list)
    dim_vals: list[float] = []
    printed: dict[str, float] = {}
    coverage_area = None
    sched_plot_total = None
    for e in msp:
        t = e.dxftype()
        counts[t] += 1
        lay = e.dxf.layer
        r = role_of(lay)
        if r:
            by_role[r].append(e)
            if t in ("TEXT", "MTEXT"):
                texts[r].append(text_of(e))
        if t == "DIMENSION":
            lu = lay.upper()
            try:
                if len(dim_vals) < 400:
                    v = e.get_measurement()
                    if isinstance(v, (int, float)) and v > 0:
                        dim_vals.append(float(v))
                if lu == "DCR_SECTION":
                    v = e.get_measurement()
                    if isinstance(v, (int, float)):
                        by_role.setdefault("section_dims", []).append(float(v))
            except Exception:
                pass
        elif t == "INSERT" and e.dxf.name.lower().startswith("blk"):
            try:
                at = {a.dxf.tag.upper(): a.dxf.text for a in e.attribs}
            except Exception:
                continue
            bn = e.dxf.name.lower()
            if bn == "blkareatable":
                for k in ("PA_FINAL", "FSI_CONSUME", "FSI_PERM_INDEX"):
                    v = num(at.get(k))
                    if v is not None:
                        printed[k] = v
            elif bn == "blkschedule_row":
                nm = (at.get("NAME") or "").strip().lower()
                v = num(at.get("NOS"))
                if nm == "coverage" and v is not None:
                    coverage_area = v
                if nm.startswith("total (plot") and v is not None:
                    sched_plot_total = v
    rec["n_entities"] = sum(counts.values())
    rec["n_dim"] = counts.get("DIMENSION", 0)
    rec["n_text"] = counts.get("TEXT", 0) + counts.get("MTEXT", 0)
    rec["n_point"] = counts.get("POINT", 0)
    rec["top_types"] = dict(counts.most_common(5))
    if rec["n_entities"] == 0:
        rec.update(status="empty", tier="D", reasons=["empty modelspace"])
        return rec

    # kind
    if rec["has_dcr"]:
        kind = "dcr"
    elif rec["survey_layer_hits"] >= 2 or (rec["n_point"] > 500 and counts.get("LINE", 0) < rec["n_point"]):
        kind = "survey"
    elif by_role.get("plot") or by_role.get("plot_h"):
        kind = "plan_named_layers"
    else:
        kind = "plan_unconventional"
    rec["kind"] = kind

    # plot polygon (exact roles first)
    plot_src, plot_polys = None, []
    for r in ("plot", "netplot", "plot_h"):
        if by_role.get(r):
            ps = entity_polygons(by_role[r])
            if ps:
                plot_src, plot_polys = r, ps
                break
    plot = max(plot_polys, key=lambda p: p.area) if plot_polys else None
    rec["plot_source"] = plot_src or ""
    rec["plot_found"] = plot is not None
    area_draw = bw = bh = None
    if plot is not None:
        minx, miny, maxx, maxy = plot.bounds
        area_draw, bw, bh = plot.area, maxx - minx, maxy - miny
        rec["plot_vertices"] = len(plot.exterior.coords) - 1
        rec["plot_is_rectangle_like"] = abs(plot.area - plot.minimum_rotated_rectangle.area) / plot.area < 0.02

    printed_plot = printed.get("PA_FINAL") or sched_plot_total
    rec["plot_area_printed_m2"] = printed_plot
    unit, method, uerr, cands, uconf = resolve_units(area_draw, bw, bh, printed_plot, declared if declared in UNIT_TO_M else None)
    rec.update(units_resolved=unit or "", units_method=method, units_err=uerr,
               units_candidates="|".join(cands), units_confidence=uconf)
    rec["insunits_mismatch"] = bool(unit and declared in UNIT_TO_M and unit != declared) or (
        unit is not None and declared == "unitless")
    u = UNIT_TO_M.get(unit) if unit else None
    if plot is not None and u:
        rec["plot_area_m2"] = round(area_draw * u * u, 2)
        rec["plot_w_m"], rec["plot_h_m"] = round(bw * u, 2), round(bh * u, 2)

    # site footprint: the proposed-work polygon drawn inside the plot (Auto-DCR _PropWork / DCR_PWORK);
    # _Building is usually the floor-plan outline elsewhere on the sheet, so it is only a fallback.
    fp, fp_src = None, ""
    for r in ("propwork", "building", "building_h"):
        if by_role.get(r):
            bp = entity_polygons(by_role[r])
            if bp:
                fp, fp_src = max(bp, key=lambda p: p.area), r
                break
    rec["building_found"] = fp is not None
    rec["footprint_source"] = fp_src
    if fp is not None and plot is not None and u:
        rec["building_area_m2"] = round(fp.area * u * u, 2)
        inside = plot.buffer(1e-6 * max(bw, bh)).contains(fp)
        rec["building_inside_plot"] = bool(inside)
        if inside:
            rec["coverage_geom_pct"] = round(fp.area / plot.area * 100, 2)
            rec["min_gap_m"] = round(plot.exterior.distance(fp) * u, 2)
            # front edge = plot edge nearest the road polygon (heuristic)
            rp = entity_polygons(by_role["road"]) if by_role.get("road") else []
            if rp:
                road_poly = max(rp, key=lambda p: p.area)
                pts = list(plot.exterior.coords)
                edges = [LineString([pts[i], pts[i + 1]]) for i in range(len(pts) - 1)]
                tol = 1e-3 * max(bw, bh)
                shared = [e.intersection(road_poly.buffer(tol)).length for e in edges]
                if max(shared) > 0.5 * min(e.length for e in edges):  # edge runs along the road, not just a corner touch
                    front = edges[shared.index(max(shared))]
                    rec["front_gap_m"] = round(front.distance(fp) * u, 2)

    # printed values
    margins: dict[str, float] = {}
    for tx in texts.get("margin", []):
        for m in MARGIN_RX.finditer(tx):
            key = re.sub(r"\s+", "", m.group(2).lower())
            margins[key] = float(m.group(1))
    rec["margins_printed"] = json.dumps(margins, sort_keys=True)
    rec["n_margins_printed"] = len(margins)
    road = None
    for tx in texts.get("road", []):
        m = ROAD_RX.search(tx)
        if m:
            road = float(m.group(1))
    rec["road_width_printed_m"] = road
    if coverage_area is not None and printed_plot:
        rec["coverage_printed_pct"] = round(coverage_area / printed_plot * 100, 2)
    if rec.get("coverage_geom_pct") is not None and rec.get("coverage_printed_pct") is not None:
        rec["coverage_delta_pct"] = round(rec["coverage_geom_pct"] - rec["coverage_printed_pct"], 2)
    if rec.get("front_gap_m") is not None and "front" in margins:
        rec["front_gap_minus_printed_m"] = round(rec["front_gap_m"] - margins["front"], 2)
    rec["far_printed"] = printed.get("FSI_CONSUME")
    sd = by_role.get("section_dims", [])
    if sd and u:
        rec["height_est_m"] = round(max(sd) * u, 2)
    fl = {re.sub(r"\s+", " ", t.strip().upper()) for t in texts.get("secfloor", []) if "FLOOR" in t.upper()}
    rec["floors_est"] = len(fl) or None
    rec["dim_median"] = round(statistics.median(dim_vals), 3) if dim_vals else None

    # tier
    reasons = []
    geom_ok = plot is not None and uconf in ("high", "medium")
    if plot is None:
        reasons.append("no closed plot polygon")
    if uconf not in ("high", "medium"):
        reasons.append("units not resolved (%s)" % method)
    printed_fields = sum(x is not None and x != 0 for x in (
        printed_plot, road, rec.get("coverage_printed_pct"), rec["far_printed"], rec.get("height_est_m"))) + (
        1 if len(margins) >= 3 else 0)
    rec["n_printed_fields"] = printed_fields
    if kind == "survey":
        tier = "S"
        reasons.append("survey-style content: candidate as-built evidence, needs matching to a design plan")
    elif geom_ok and uconf == "high" and len(margins) >= 3 and road is not None and (
            rec.get("coverage_printed_pct") is not None or rec["far_printed"] is not None):
        tier = "A"
    elif geom_ok:
        tier = "B"
        if len(margins) < 3:
            reasons.append("setbacks not printed")
        if road is None:
            reasons.append("road width not printed")
        if uconf == "medium":
            reasons.append("units rest on plausibility only")
    else:
        tier = "C"
    if rec.get("building_found") and rec.get("building_inside_plot") is False:
        reasons.append("site footprint not found inside plot polygon")
    rec["tier"] = tier
    rec["reasons"] = reasons
    return rec


def load_done(jsonl: str) -> dict[str, dict]:
    done: dict[str, dict] = {}
    if os.path.exists(jsonl):
        with open(jsonl) as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    done[r["file"]] = r
                except Exception:
                    pass
    return done


FIELDS = ["file", "tier", "status", "kind", "size_mb", "parse_s", "acadver", "insunits_declared", "units_resolved",
          "units_method", "units_confidence", "units_err", "insunits_mismatch", "n_layers", "dcr_layer_count",
          "n_entities", "n_dim", "n_text", "n_point", "plot_found", "plot_source", "plot_vertices",
          "plot_is_rectangle_like", "plot_area_printed_m2", "plot_area_m2", "plot_w_m", "plot_h_m",
          "building_found", "footprint_source", "building_inside_plot", "building_area_m2", "coverage_geom_pct",
          "coverage_printed_pct", "coverage_delta_pct", "min_gap_m", "front_gap_m", "front_gap_minus_printed_m",
          "far_printed", "road_width_printed_m", "n_margins_printed", "margins_printed", "height_est_m",
          "floors_est", "n_printed_fields", "reasons", "error"]


def write_reports(out: str, done: dict[str, dict]) -> None:
    rows = sorted(done.values(), key=lambda r: r["file"])
    with open(os.path.join(out, "triage.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            r = dict(r)
            r["reasons"] = "; ".join(r.get("reasons", []))
            w.writerow(r)
    tiers = collections.Counter(r.get("tier", "?") for r in rows)
    kinds = collections.Counter(r.get("kind", "-") for r in rows)
    status = collections.Counter(r.get("status") for r in rows)
    ok = [r for r in rows if r.get("status") == "ok"]
    summ = {
        "files": len(rows), "tiers": dict(tiers), "kinds": dict(kinds), "status": dict(status),
        "declared_insunits": dict(collections.Counter(r.get("insunits_declared") for r in ok)),
        "resolved_units": dict(collections.Counter(r.get("units_resolved") or "unresolved" for r in ok)),
        "units_confidence": dict(collections.Counter(r.get("units_confidence") for r in ok)),
        "units_method": dict(collections.Counter(r.get("units_method") for r in ok)),
        "insunits_mismatch": sum(1 for r in ok if r.get("insunits_mismatch")),
        "plot_found": sum(1 for r in ok if r.get("plot_found")),
        "margins>=3": sum(1 for r in ok if (r.get("n_margins_printed") or 0) >= 3),
        "road_width_printed": sum(1 for r in ok if r.get("road_width_printed_m") is not None),
        "coverage_printed": sum(1 for r in ok if r.get("coverage_printed_pct") is not None),
        "far_printed": sum(1 for r in ok if r.get("far_printed") is not None),
        "height_est": sum(1 for r in ok if r.get("height_est_m") is not None),
        "building_inside_plot": sum(1 for r in ok if r.get("building_inside_plot")),
        "building_outside_plot": sum(1 for r in ok if r.get("building_inside_plot") is False),
    }
    with open(os.path.join(out, "triage_summary.json"), "w") as fh:
        json.dump(summ, fh, indent=2)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--out", default="triage_out")
    ap.add_argument("--budget", type=float, default=150, help="seconds before no new file is started (0 = no limit)")
    ap.add_argument("--timeout", type=int, default=100, help="per-file timeout in seconds")
    ap.add_argument("--max-mb", type=float, default=60)
    ap.add_argument("--retry-status", default="", help="re-run files whose stored status equals this (e.g. timeout)")
    ap.add_argument("--retry-tier", default="", help="comma list of stored tiers to re-run (e.g. A,B)")
    ap.add_argument("--report-only", action="store_true")
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    jsonl = os.path.join(a.out, "triage.jsonl")
    done = load_done(jsonl)
    if a.report_only:
        write_reports(a.out, done)
        print("report written for", len(done), "files")
        return 0

    files = sorted(glob.glob(os.path.join(a.folder, "*.dxf")) + glob.glob(os.path.join(a.folder, "*.DXF")),
                   key=os.path.getsize)
    tiers = {t.strip() for t in a.retry_tier.split(",") if t.strip()}

    def needs_run(f):
        r = done.get(os.path.basename(f))
        return r is None or (a.retry_status and r.get("status") == a.retry_status) or (tiers and r.get("tier") in tiers and r.get("rev") != REV)

    todo = [f for f in files if needs_run(f)]
    
    if hasattr(signal, "SIGALRM"):
        signal.signal(signal.SIGALRM, _alarm)

    start, n = time.time(), 0
    n_done_now: set = set()

    for f in todo:
        if a.budget and time.time() - start > a.budget:
            break

        if hasattr(signal, "SIGALRM"):
            signal.alarm(a.timeout)

        try:
            rec = triage_file(f, a.max_mb)
        except FileTimeout:
            rec = {
                "file": os.path.basename(f),
                "size_mb": round(os.path.getsize(f) / 1e6, 2),
                "status": "timeout",
                "tier": "D",
                "reasons": ["parse exceeded --timeout %ds" % a.timeout],
                "error": ""
            }
        except MemoryError:
            rec = {
                "file": os.path.basename(f),
                "size_mb": round(os.path.getsize(f) / 1e6, 2),
                "status": "memory",
                "tier": "D",
                "reasons": ["out of memory"],
                "error": ""
            }
        except Exception as exc:
            rec = {
                "file": os.path.basename(f),
                "size_mb": round(os.path.getsize(f) / 1e6, 2),
                "status": "error",
                "tier": "D",
                "reasons": ["unexpected error"],
                "error": type(exc).__name__ + ": " + str(exc)[:120]
            }
        finally:
            if hasattr(signal, "SIGALRM"):
                signal.alarm(0)

        rec["rev"] = REV
        done[rec["file"]] = rec
        n_done_now.add(rec["file"])
        with open(jsonl, "a") as fh:  # last record per file wins on reload
            fh.write(json.dumps(rec, default=str) + "\n")
        n += 1
        gc.collect()
    remaining = [f for f in todo if os.path.basename(f) not in n_done_now]
    write_reports(a.out, done)
    print("processed %d this run in %.0fs; %d/%d total done; %d remaining"
          % (n, time.time() - start, len(done), len(files), len(remaining)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
