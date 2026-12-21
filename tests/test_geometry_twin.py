"""Tests for backend/twin/geometry.py using a synthetic Auto-DCR-style DXF (no real drawings needed).

Layout (metres, drawing units declared as inches on purpose): a 15 x 18 plot, the road along the bottom edge,
a 9 x 10 proposed-work footprint with gaps front 4.5 / rear 3.5 / left 2.5 / right 3.5.
"""
from __future__ import annotations

import ezdxf
import pytest

from backend.compliance.engine import JsonFileRuleEngine
from backend.twin import geometry as G


def _make_dxf(path, front_label: float = 4.5, rear_label: float = 3.5):
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 1  # deliberately wrong: the drawing is in metres
    for name in ("_Plot", "_PropWork", "_MainRoad", "DCR_MARGIN"):
        doc.layers.add(name)
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (15, 0), (15, 18), (0, 18)], close=True, dxfattribs={"layer": "_Plot"})
    # footprint: x 2.5..11.5 (left 2.5, right 3.5), y 4.5..14.5 (front/bottom 4.5, rear/top 3.5)
    msp.add_lwpolyline([(2.5, 4.5), (11.5, 4.5), (11.5, 14.5), (2.5, 14.5)], close=True,
                       dxfattribs={"layer": "_PropWork"})
    msp.add_lwpolyline([(-5, -3), (20, -3), (20, 0), (-5, 0)], close=True, dxfattribs={"layer": "_MainRoad"})
    msp.add_text(f"{front_label:.2f} Front Margin", dxfattribs={"layer": "DCR_MARGIN", "insert": (5, 1)})
    msp.add_text(f"{rear_label:.2f} Rear Margin", dxfattribs={"layer": "DCR_MARGIN", "insert": (5, 17)})
    doc.saveas(path)


@pytest.fixture(scope="module")
def engine():
    return JsonFileRuleEngine()


def test_geometry_measurements(tmp_path):
    f = tmp_path / "a.dxf"
    _make_dxf(f)
    sg = G.load_site(str(f), "m", "printed_area", "high", name="a")
    m = G.measure(sg)
    assert m["plot_area"] == pytest.approx(270.0)
    assert m["inside"] is True
    assert m["fp_area"] == pytest.approx(90.0)
    assert m["coverage_pct"] == pytest.approx(90 / 270 * 100)
    sb = m["setbacks"]
    assert sb["front"] == pytest.approx(4.5) and sb["rear"] == pytest.approx(3.5)
    # left/right follow the viewer standing on the road looking into the plot
    assert sb["left"] == pytest.approx(2.5) and sb["right"] == pytest.approx(3.5)


def test_unit_scale_is_applied(tmp_path):
    f = tmp_path / "b.dxf"
    _make_dxf(f)
    sg = G.load_site(str(f), "ft", "plausibility_unique", "medium", name="b")  # pretend drawing units are feet
    assert G.measure(sg)["plot_area"] == pytest.approx(270.0 * 0.3048 ** 2)


def test_irregular_plot_is_not_guessed(tmp_path):
    doc = ezdxf.new("R2018")
    doc.layers.add("_Plot")
    doc.layers.add("_MainRoad")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (15, 0), (15, 18), (7, 22), (0, 18)], close=True, dxfattribs={"layer": "_Plot"})
    msp.add_lwpolyline([(-5, -3), (20, -3), (20, 0), (-5, 0)], close=True, dxfattribs={"layer": "_MainRoad"})
    f = tmp_path / "c.dxf"
    doc.saveas(f)
    sg = G.load_site(str(f), "m", "printed_area", "high")
    assert G.classify_sides(sg.plot, sg.road) is None  # five sides: refuse, do not guess


def test_missing_plot_raises(tmp_path):
    doc = ezdxf.new("R2018")
    f = tmp_path / "d.dxf"
    doc.saveas(f)
    with pytest.raises(ValueError):
        G.load_site(str(f), "m", "printed_area", "high")


def test_plan_and_engine_agree_with_labels(tmp_path, engine):
    f = tmp_path / "e.dxf"
    _make_dxf(f, front_label=4.5, rear_label=3.5)
    sg = G.load_site(str(f), "m", "printed_area", "high")
    plan, notes = G.build_plan(sg, "t-agree")
    assert plan.setbacks.front.confidence.level.value == "HIGH"
    assert notes["cross_checks"]["front"].startswith("agree")
    ev = G.evaluate(plan, engine)
    assert "CONFLICTING_EVIDENCE" not in ev["counts"]


def test_disagreeing_label_becomes_conflict_not_verdict(tmp_path, engine):
    f = tmp_path / "g.dxf"
    _make_dxf(f, front_label=3.0)  # geometry says 4.5
    sg = G.load_site(str(f), "m", "printed_area", "high")
    plan, _ = G.build_plan(sg, "t-conflict", cross_check="symmetric")
    assert plan.setbacks.front.confidence.level.value == "CONFLICTING"
    assert plan.setbacks.front.value is None
    # 'none' ignores the label; 'directional' accepts a drawn gap larger than the printed minimum
    assert G.build_plan(sg, "t", cross_check="none")[0].setbacks.front.confidence.level.value == "HIGH"
    assert G.build_plan(sg, "t", cross_check="directional")[0].setbacks.front.confidence.level.value == "HIGH"


def test_shift_changes_gap_and_slack_is_bounded(tmp_path, engine):
    f = tmp_path / "h.dxf"
    _make_dxf(f)
    sg = G.load_site(str(f), "m", "printed_area", "high")
    moved = G.shift_footprint(sg, "front", 1.0)
    assert G.measure(moved)["setbacks"]["front"] == pytest.approx(3.5)
    plan, _ = G.build_plan(sg, "t", cross_check="none")
    base = G.evaluate(plan, engine)["rule_status"]
    s = G.slack(sg, "left", engine, base)
    assert s is None or 0.0 <= s <= 3.0
