"""Runtime entry point for the geometric twin: DXF path -> NormalizedPlan, or a clear refusal.

`backend/twin/geometry.py` needs the drawing unit up front. The experiments resolve it in a separate triage
pass; this module does the minimal equivalent at upload time so the API does not depend on `experiments/`.

Policy: when the unit cannot be calibrated against the printed plot area (HIGH) or fixed by plausibility alone
(MEDIUM), or there is no closed plot polygon, this raises `GeometricTwinUnavailable` and the caller falls back
to the existing DXF extractor. It never guesses a unit.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

import ezdxf
from ezdxf import recover

from backend.twin import geometry as G

logger = logging.getLogger(__name__)
logging.getLogger("ezdxf").setLevel(logging.CRITICAL)

SQFT_TO_SQM = 0.09290304
INSUNITS = {1: "in", 2: "ft", 4: "mm", 5: "cm", 6: "m"}
ACCEPTED_CONFIDENCE = {"high", "medium"}


class GeometricTwinUnavailable(Exception):
    """The geometric twin cannot responsibly read this drawing; use the existing extractor."""


def resolve_units(area_draw: Optional[float], bbox_w: Optional[float], bbox_h: Optional[float],
                  printed_m2: Optional[float], declared: Optional[str]):
    """Same policy as experiments/dxf_triage.resolve_units. Returns (unit, method, confidence)."""
    if not area_draw:
        return None, "no_plot_polygon", "none"
    if printed_m2:
        for label, target in (("printed_area", printed_m2), ("printed_area_sqft", printed_m2 * SQFT_TO_SQM)):
            best = None
            for name, u in G.UNIT_TO_M.items():
                err = abs(area_draw * u * u - target) / target
                if best is None or err < best[1]:
                    best = (name, err)
            if best and best[1] <= 0.03:
                return best[0], label, "high"
    plaus = []
    for name, u in G.UNIT_TO_M.items():
        a = area_draw * u * u
        w, h = (bbox_w or 0) * u, (bbox_h or 0) * u
        if 25 <= a <= 6000 and 3 <= min(w, h) and max(w, h) <= 150:
            plaus.append(name)
    if len(plaus) == 1:
        return plaus[0], "plausibility_unique", "medium"
    if declared in plaus:
        return declared, "plausibility_declared_among_%d" % len(plaus), "low"
    return None, "ambiguous" if plaus else "implausible", "none"


def _peek(path: str) -> dict[str, Any]:
    try:
        doc = ezdxf.readfile(path)
    except Exception:
        doc, _ = recover.readfile(path)
    plot_ents, printed_plot = [], None
    for e in doc.modelspace():
        if G.ROLE.get(e.dxf.layer.upper()) == "plot":
            plot_ents.append(e)
        if e.dxftype() == "INSERT" and e.dxf.name.lower() == "blkareatable":
            try:
                at = {a.dxf.tag.upper(): a.dxf.text for a in e.attribs}
                printed_plot = G._num(at.get("PA_FINAL")) or printed_plot
            except Exception:
                pass
    polys = G._polys(plot_ents)
    plot = max(polys, key=lambda p: p.area) if polys else None
    declared = INSUNITS.get(int(doc.header.get("$INSUNITS", 0) or 0))
    return {"plot": plot, "printed_plot": printed_plot, "declared": declared}


def build_geometric_plan(dxf_path: str, plan_id: str, cross_check: str = "symmetric"):
    """Return (NormalizedPlan, info). Raises GeometricTwinUnavailable instead of guessing."""
    try:
        peek = _peek(str(dxf_path))
    except Exception as exc:  # unreadable file
        raise GeometricTwinUnavailable(f"DXF could not be parsed ({type(exc).__name__})") from exc
    plot = peek["plot"]
    if plot is None:
        raise GeometricTwinUnavailable("no closed plot polygon on a recognised Auto-DCR plot layer")
    minx, miny, maxx, maxy = plot.bounds
    unit, method, conf = resolve_units(plot.area, maxx - minx, maxy - miny, peek["printed_plot"], peek["declared"])
    if unit is None or conf not in ACCEPTED_CONFIDENCE:
        raise GeometricTwinUnavailable(f"drawing unit not reliably resolvable ({method}, confidence {conf})")
    try:
        sg = G.load_site(str(dxf_path), unit, method, conf, name=plan_id)
        plan, notes = G.build_plan(sg, plan_id, cross_check=cross_check)
    except Exception as exc:
        raise GeometricTwinUnavailable(f"geometry build failed ({type(exc).__name__}: {exc})") from exc
    info = {"unit": unit, "units_method": method, "units_confidence": conf, "cross_checks": notes.get("cross_checks", {}),
            "has_footprint": sg.footprint is not None}
    return plan, info
