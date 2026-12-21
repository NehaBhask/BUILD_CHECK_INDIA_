"""Geometric site twin built from native CAD (DXF) drawings.

Scope (what this is and is not)
-------------------------------
Input is the *design* geometry of one site (plot, proposed-work footprint, road) from a native DXF that follows
the Auto-DCR layer conventions. Values are measured from polygons instead of read from printed labels, then
cross-checked against the printed Auto-DCR values on the same sheet. Scenarios (shifting the footprint, adding a
floor) are re-evaluated by the unmodified deterministic rule engine.

It has NO as-built survey data, NO sensor feed and NO georeference. "Twin" here means: a versioned design-state
with geometry-driven what-if, nothing more. Printed values come from the same drawing software, so agreement
between geometry and printed labels validates the extraction, not the drawing against the real site.

Confidence policy (a proposal, to be reviewed):
  * lengths/areas measured from polygons: HIGH when the unit was calibrated against the printed plot area,
    MEDIUM when it rests on plausibility only
  * a setback that disagrees with the printed margin by more than max(0.15 m, 5 %) becomes CONFLICTING
  * printed road width: HIGH (printed text, independent of unit scale)
  * FAR (printed FSI) and floor count: MEDIUM (software-derived / counted labels)
  * height from section dimensions: MEDIUM only if the floor dimensions add up to the total, else LOW
"""
from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field
from typing import Any, Optional

import ezdxf
from shapely import affinity
from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize, unary_union

from backend.schemas.enums import ConfidenceLevel
from backend.schemas.evidence import Confidence, Conflict, ValueField
from backend.schemas.normalized_plan import (BuildingSection, NormalizedPlan, PlotSection, RoadSection,
                                             SetbackSection)
from backend.schemas.units import UnitValue

UNIT_TO_M = {"m": 1.0, "mm": 0.001, "cm": 0.01, "in": 0.0254, "ft": 0.3048}
ROLE = {"_PLOT": "plot", "DCR_SPLOT": "plot", "_PROPWORK": "footprint", "DCR_PWORK": "footprint",
        "_MAINROAD": "road", "DCR_MROAD": "road", "DCR_MARGIN": "margin", "DCR_SECTION": "section",
        "_FLOORINSECTION": "secfloor", "DCR_SECFLR": "secfloor"}
MARGIN_RX = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(front|rear|side\s*1|side\s*2)\s*margin", re.I)
ROAD_RX = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*m\.?\s*wide\s*road", re.I)
STOREY_M = 3.0  # assumption used only by the add-floor scenario


# --------------------------------------------------------------------------- loading
def _polys(ents) -> list[Polygon]:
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
            p = p if p.is_valid else p.buffer(0)
            if p.area > 0 and p.geom_type == "Polygon":
                polys.append(p)
        elif len(pts) >= 2:
            lines.append(LineString(pts))
    if not polys and lines:
        polys = [p for p in polygonize(unary_union(lines)) if p.area > 0]
    return polys


def _num(s) -> Optional[float]:
    try:
        return float(str(s).replace(",", "").strip())
    except ValueError:
        return None


@dataclass
class SiteGeometry:
    """Design geometry in metres plus the printed values found on the same sheet."""
    name: str
    plot: Polygon
    footprint: Optional[Polygon]
    road: Optional[Polygon]
    units_conf: str                      # 'high' | 'medium' (from triage)
    units_method: str
    printed_margins: dict[str, float] = field(default_factory=dict)
    printed_road_width: Optional[float] = None
    printed_far: Optional[float] = None
    printed_coverage_pct: Optional[float] = None
    section_dims: list[float] = field(default_factory=list)
    floor_labels: int = 0

    def copy_with(self, footprint: Optional[Polygon]) -> "SiteGeometry":
        c = copy.copy(self)
        c.footprint = footprint
        return c


def load_site(path: str, unit: str, units_method: str, units_conf: str, name: Optional[str] = None) -> SiteGeometry:
    u = UNIT_TO_M[unit]
    doc = ezdxf.readfile(path)
    by: dict[str, list] = {}
    texts: dict[str, list[str]] = {}
    section_dims: list[float] = []
    far = cov_area = plot_total = None
    for e in doc.modelspace():
        role = ROLE.get(e.dxf.layer.upper())
        if role:
            by.setdefault(role, []).append(e)
            if e.dxftype() in ("TEXT", "MTEXT"):
                try:
                    texts.setdefault(role, []).append(e.dxf.text if e.dxftype() == "TEXT" else e.plain_text())
                except Exception:
                    pass
            if role == "section" and e.dxftype() == "DIMENSION":
                try:
                    v = e.get_measurement()
                    if isinstance(v, (int, float)):
                        section_dims.append(float(v) * u)
                except Exception:
                    pass
        if e.dxftype() == "INSERT" and e.dxf.name.lower().startswith("blk"):
            try:
                at = {a.dxf.tag.upper(): a.dxf.text for a in e.attribs}
            except Exception:
                continue
            bn = e.dxf.name.lower()
            if bn == "blkareatable":
                far = _num(at.get("FSI_CONSUME")) if _num(at.get("FSI_CONSUME")) is not None else far
                plot_total = _num(at.get("PA_FINAL")) or plot_total
            elif bn == "blkschedule_row":
                nm = (at.get("NAME") or "").strip().lower()
                if nm == "coverage":
                    cov_area = _num(at.get("NOS"))

    def scaled(role: str) -> Optional[Polygon]:
        ps = _polys(by.get(role, []))
        if not ps:
            return None
        return affinity.scale(max(ps, key=lambda p: p.area), u, u, origin=(0, 0))

    plot = scaled("plot")
    if plot is None:
        raise ValueError("no closed plot polygon")
    margins = {}
    for tx in texts.get("margin", []):
        for m in MARGIN_RX.finditer(tx):
            margins[re.sub(r"\s+", "", m.group(2).lower())] = float(m.group(1))
    road_w = None
    for tx in texts.get("road", []):
        m = ROAD_RX.search(tx)
        if m:
            road_w = float(m.group(1))
    floors = {re.sub(r"\s+", " ", t.strip().upper()) for t in texts.get("secfloor", []) if "FLOOR" in t.upper()}
    cov_pct = (cov_area / plot_total * 100) if (cov_area and plot_total) else None
    return SiteGeometry(name=name or path, plot=plot, footprint=scaled("footprint"), road=scaled("road"),
                        units_conf=units_conf, units_method=units_method, printed_margins=margins,
                        printed_road_width=road_w, printed_far=far, printed_coverage_pct=cov_pct,
                        section_dims=sorted(section_dims), floor_labels=len(floors))


# --------------------------------------------------------------------------- geometry reasoning
@dataclass
class Sides:
    edges: dict[str, LineString]           # front, rear, left, right
    normals: dict[str, tuple[float, float]]  # outward unit normals


def _clean_ring(poly: Polygon, tol: float = 0.01) -> list[tuple[float, float]]:
    pts = list(poly.exterior.coords)[:-1]
    changed = True
    while changed and len(pts) > 3:
        changed = False
        for i in range(len(pts)):
            a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            if LineString([a, c]).distance(LineString([b, b]).centroid) < tol:
                pts.pop(i)
                changed = True
                break
    return pts


def classify_sides(plot: Polygon, road: Optional[Polygon]) -> Optional[Sides]:
    """front/rear/left/right for a four-sided plot whose front edge runs along the road polygon.
    Returns None for irregular plots or when no edge runs along the road (never guesses)."""
    if road is None:
        return None
    pts = _clean_ring(plot)
    if len(pts) != 4:
        return None
    edges = [LineString([pts[i], pts[(i + 1) % 4]]) for i in range(4)]
    tol = 0.02
    shared = [e.intersection(road.buffer(tol)).length for e in edges]
    k = max(range(4), key=lambda i: shared[i])
    if shared[k] < 0.5 * min(e.length for e in edges):
        return None
    front, rear = edges[k], edges[(k + 2) % 4]
    c = plot.centroid
    fm = front.centroid
    d = (c.x - fm.x, c.y - fm.y)
    left_vec = (-d[1], d[0])
    s1, s2 = edges[(k + 1) % 4], edges[(k + 3) % 4]
    side = {"left": s1, "right": s2}
    if ((s1.centroid.x - c.x) * left_vec[0] + (s1.centroid.y - c.y) * left_vec[1]) < 0:
        side = {"left": s2, "right": s1}
    e_map = {"front": front, "rear": rear, **side}
    normals = {}
    for n, e in e_map.items():
        (x1, y1), (x2, y2) = e.coords[0], e.coords[-1]
        nx, ny = (y2 - y1), -(x2 - x1)
        L = math.hypot(nx, ny) or 1.0
        nx, ny = nx / L, ny / L
        if (e.centroid.x - c.x) * nx + (e.centroid.y - c.y) * ny < 0:
            nx, ny = -nx, -ny
        normals[n] = (nx, ny)
    return Sides(e_map, normals)


def measure(sg: SiteGeometry) -> dict[str, Any]:
    m: dict[str, Any] = {"plot_area": sg.plot.area, "plot_w": None, "plot_d": None, "fp_area": None, "fp_w": None,
                         "fp_d": None, "coverage_pct": None, "setbacks": None, "inside": None}
    sides = classify_sides(sg.plot, sg.road)
    if sides:
        m["plot_w"] = sides.edges["front"].length
        m["plot_d"] = (sides.edges["left"].length + sides.edges["right"].length) / 2
    else:
        r = sg.plot.minimum_rotated_rectangle.exterior.coords
        a, b = math.dist(r[0], r[1]), math.dist(r[1], r[2])
        m["plot_w"], m["plot_d"] = max(a, b), min(a, b)
    if sg.footprint is not None:
        fp = sg.footprint
        m["inside"] = sg.plot.buffer(1e-6).contains(fp)
        r = fp.minimum_rotated_rectangle.exterior.coords
        a, b = math.dist(r[0], r[1]), math.dist(r[1], r[2])
        m["fp_w"], m["fp_d"] = max(a, b), min(a, b)
        m["fp_area"] = fp.area
        if m["inside"]:
            m["coverage_pct"] = fp.area / sg.plot.area * 100
            if sides:
                m["setbacks"] = {n: e.distance(fp) for n, e in sides.edges.items()}
    return m


def shift_footprint(sg: SiteGeometry, direction: str, metres: float) -> SiteGeometry:
    sides = classify_sides(sg.plot, sg.road)
    if sides is None or sg.footprint is None:
        raise ValueError("cannot shift: sides or footprint unavailable")
    nx, ny = sides.normals[direction]
    return sg.copy_with(affinity.translate(sg.footprint, nx * metres, ny * metres))


# --------------------------------------------------------------------------- NormalizedPlan
def _vf(value: float, unit: str, level: ConfidenceLevel, reason: str, source: str, score: Optional[float] = None):
    return ValueField[float](value=round(float(value), 4),
                             normalized_value=UnitValue(magnitude=float(value), unit=unit),
                             confidence=Confidence(level=level, score=score, reason=reason), source=source)


def _tol(printed: float) -> float:
    return max(0.15, 0.05 * abs(printed))


def build_plan(sg: SiteGeometry, plan_id: str, building_use: str = "residential",
               development_area: str = "A", cross_check: str = "symmetric") -> tuple[NormalizedPlan, dict[str, Any]]:
    """NormalizedPlan from geometry. Returns (plan, notes) where notes lists cross-check outcomes.

    cross_check: 'symmetric' marks a setback CONFLICTING when it disagrees with the printed margin by more than
    max(0.15 m, 5 %) in either direction; 'directional' (exploratory hypothesis, not validated) treats the printed
    margin as a declared minimum and flags a conflict only when the drawn gap is smaller; 'none' ignores printed
    margins (geometry alone, single source)."""
    m = measure(sg)
    base = ConfidenceLevel.HIGH if sg.units_conf == "high" else ConfidenceLevel.MEDIUM
    src = "CAD geometry (DXF polygons)"
    why = ("unit scale calibrated against the printed plot area" if sg.units_conf == "high"
           else "unit scale rests on plausibility only")
    miss = lambda r: ValueField.missing(r)  # noqa: E731
    notes: dict[str, Any] = {"cross_checks": {}}

    plot = PlotSection(width=_vf(m["plot_w"], "m", base, why, src), depth=_vf(m["plot_d"], "m", base, why, src),
                       area=_vf(m["plot_area"], "sq_m", base, why, src))
    if m["fp_area"] is not None and m["inside"]:
        building = BuildingSection(
            width=_vf(m["fp_w"], "m", base, why, src), depth=_vf(m["fp_d"], "m", base, why, src),
            footprint_area=_vf(m["fp_area"], "sq_m", base, why, src),
            floor_count=(ValueField[int](value=sg.floor_labels, confidence=Confidence(
                level=ConfidenceLevel.MEDIUM, reason="counted floor labels in the section view"),
                source="DCR section labels") if sg.floor_labels else None))
        cov = _vf(m["coverage_pct"], "%", base, why, src)
    else:
        r = "no proposed-work footprint inside the plot polygon"
        building = BuildingSection(width=miss(r), depth=miss(r), footprint_area=miss(r))
        cov = miss(r)

    # setbacks with cross-check against printed margins
    sb: dict[str, ValueField] = {}
    geo = m["setbacks"]
    if geo is None:
        r = "sides cannot be classified (irregular plot, no road edge, or no footprint)"
        sb = {k: miss(r) for k in ("front", "rear", "left", "right")}
    else:
        pm = sg.printed_margins
        printed = {"front": pm.get("front"), "rear": pm.get("rear")}
        pair = sorted(v for k, v in pm.items() if k.startswith("side"))
        for side in ("front", "rear", "left", "right"):
            g = geo[side]
            if side in ("front", "rear"):
                p = printed[side]
            else:
                # side1/side2 have no left/right meaning in the label; compare the sorted pair
                p = None
                if len(pair) == 2:
                    other = geo["right" if side == "left" else "left"]
                    p = pair[0] if g <= other else pair[1]
            if cross_check == "none":
                p = None
            if p is None:
                sb[side] = _vf(g, "m", min(base, ConfidenceLevel.MEDIUM, key=lambda x: ["HIGH", "MEDIUM", "LOW"].index(x.value)),
                               "single source (printed margin not used)" if cross_check == "none"
                               else "single source (no printed margin to cross-check)", src)
                notes["cross_checks"][side] = "no printed margin"
            elif (g < p - _tol(p)) if cross_check == "directional" else (abs(g - p) > _tol(p)):
                c = Conflict(description=f"{side} setback: geometry {g:.2f} m vs printed margin {p:.2f} m",
                             conflicting_raw_values=[UnitValue(magnitude=g, unit="m"), UnitValue(magnitude=p, unit="m")],
                             conflicting_sources=[src, "DCR printed margin label"])
                sb[side] = ValueField.conflicting(c)
                notes["cross_checks"][side] = f"CONFLICT geom {g:.2f} vs printed {p:.2f}"
            else:
                sb[side] = _vf(g, "m", base, why + "; consistent with printed margin", src)
                notes["cross_checks"][side] = (f"agree geom {g:.2f} vs printed {p:.2f}" if abs(g - p) <= _tol(p)
                                               else f"geom {g:.2f} above printed {p:.2f} (printed read as minimum)")
    setbacks = SetbackSection(**sb)

    road = RoadSection(width=(_vf(sg.printed_road_width, "m", ConfidenceLevel.HIGH, "printed road-width label",
                                  "DCR road label") if sg.printed_road_width else miss("road width not printed")))
    far = (_vf(sg.printed_far, "ratio", ConfidenceLevel.MEDIUM, "FSI printed by the CAD tool, not re-derived",
               "DCR area table") if sg.printed_far is not None else miss("FAR not printed"))

    height = None
    d = sorted(sg.section_dims)
    if d:
        tot, parts = d[-1], d[:-1]
        ok = bool(parts) and abs(tot - sum(parts)) <= 0.15
        height = _vf(tot, "m", ConfidenceLevel.MEDIUM if ok else ConfidenceLevel.LOW,
                     "section dimensions add up to the total" if ok else "section dimensions do not add up",
                     "DCR section dimensions")
        notes["height_consistent"] = ok

    plan = NormalizedPlan(
        plan_id=plan_id, source_document_id=plan_id, plot=plot, building=building, road=road, setbacks=setbacks,
        coverage=cov, far=far, building_height_estimated=height,
        metadata={"building_use": building_use, "development_area": development_area,
                  "context_note": "reviewer context assumed for the experiment, not read from the drawing"})
    return plan, notes


# --------------------------------------------------------------------------- evaluation & scenarios
def evaluate(plan: NormalizedPlan, engine, municipality: str = "BBMP") -> dict[str, Any]:
    import json
    comp = engine.evaluate_plan(plan, municipality)
    results = [json.loads(r.model_dump_json()) for r in comp.rule_results]
    live = {r["rule_id"]: r["status"] for r in results if r["status"] != "NOT_APPLICABLE"}
    return {"overall": comp.overall_status.value, "counts": comp.count_by_status(), "rule_status": live,
            "results": results}


def plan_with_extra_floor(plan: NormalizedPlan, fp_area: float, plot_area: float) -> Optional[NormalizedPlan]:
    """Scenario: one more full-footprint storey (assumes STOREY_M and that the new floor equals the footprint)."""
    if plan.building_height_estimated is None or plan.building_height_estimated.value is None \
            or plan.far.value is None:
        return None
    p = plan.model_copy(deep=True)
    h = p.building_height_estimated
    p.building_height_estimated = _vf(h.value + STOREY_M, "m", h.confidence.level, "scenario: +1 storey",
                                      "scenario")
    p.far = _vf(plan.far.value + fp_area / plot_area, "ratio", plan.far.confidence.level, "scenario: +1 storey",
                "scenario")
    return p


def slack(sg: SiteGeometry, direction: str, engine, base_status: dict[str, str], hi: float = 3.0) -> Optional[float]:
    """Largest shift (m) toward `direction` before the footprint leaves the plot or any rule newly FAILs.
    Bisection assumes the flip is monotonic in the shift; returns hi when nothing flips up to hi."""
    base_fail = {k for k, v in base_status.items() if v == "FAIL"}

    def bad(s: float) -> bool:
        try:
            moved = shift_footprint(sg, direction, s)
        except ValueError:
            return True
        if not sg.plot.buffer(1e-6).contains(moved.footprint):
            return True
        plan, _ = build_plan(moved, "scn", cross_check="none")
        ev = evaluate(plan, engine)
        return bool({k for k, v in ev["rule_status"].items() if v == "FAIL"} - base_fail)

    if bad(0.0):
        return None
    if not bad(hi):
        return hi
    lo, up = 0.0, hi
    for _ in range(8):
        mid = (lo + up) / 2
        lo, up = (mid, up) if not bad(mid) else (lo, mid)
    return round(lo, 2)
