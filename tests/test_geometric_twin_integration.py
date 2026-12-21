"""Integration of the geometric twin into the DXF upload path (backend/app/routes/analyze.py).

Uses a synthetic Auto-DCR-style DXF only. The flag defaults to off, so the first test pins that the existing
extractor stays the default; the others cover the opt-in path and its fall-back to the existing extractor.
"""
from __future__ import annotations

from types import SimpleNamespace

import ezdxf
import pytest

import backend.app.routes.analyze as analyze_mod
from backend.config import Settings
from backend.twin.runtime import GeometricTwinUnavailable, build_geometric_plan, resolve_units


def _make_dxf(path, printed_area: float | None = 270.0, with_plot: bool = True):
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 1  # deliberately wrong: the drawing is in metres
    for name in ("_Plot", "_PropWork", "_MainRoad", "DCR_MARGIN"):
        doc.layers.add(name)
    msp = doc.modelspace()
    if with_plot:
        msp.add_lwpolyline([(0, 0), (15, 0), (15, 18), (0, 18)], close=True, dxfattribs={"layer": "_Plot"})
    msp.add_lwpolyline([(2.5, 4.5), (11.5, 4.5), (11.5, 14.5), (2.5, 14.5)], close=True,
                       dxfattribs={"layer": "_PropWork"})
    msp.add_lwpolyline([(-5, -3), (20, -3), (20, 0), (-5, 0)], close=True, dxfattribs={"layer": "_MainRoad"})
    msp.add_text("4.50 Front Margin", dxfattribs={"layer": "DCR_MARGIN", "insert": (5, 1)})
    msp.add_text("3.50 Rear Margin", dxfattribs={"layer": "DCR_MARGIN", "insert": (5, 17)})
    if printed_area is not None:
        blk = doc.blocks.new("BLKAREATABLE")
        blk.add_attdef("PA_FINAL", (0, 0))
        msp.add_blockref("BLKAREATABLE", (30, 0)).add_auto_attribs({"PA_FINAL": f"{printed_area:.2f}"})
    doc.saveas(path)


def test_flag_defaults_to_off():
    assert Settings().geometric_twin_enabled is False


def test_unit_resolution_prefers_printed_area():
    assert resolve_units(270.0, 15, 18, 270.0, "in")[0::2] == ("m", "high")
    assert resolve_units(270.0, 15, 18, None, "in")[0] is None  # m and ft both plausible, declared unit implausible


def test_geometric_plan_from_calibrated_dxf(tmp_path):
    f = tmp_path / "ok.dxf"
    _make_dxf(f)
    plan, info = build_geometric_plan(str(f), "p1")
    assert info["unit"] == "m" and info["units_confidence"] == "high"
    assert plan.plot.area.value == pytest.approx(270.0)
    assert plan.setbacks.front.value == pytest.approx(4.5)


def test_refuses_instead_of_guessing_unit(tmp_path):
    f = tmp_path / "ambiguous.dxf"
    _make_dxf(f, printed_area=None)
    with pytest.raises(GeometricTwinUnavailable):
        build_geometric_plan(str(f), "p2")


def test_refuses_without_plot_polygon(tmp_path):
    f = tmp_path / "noplot.dxf"
    _make_dxf(f, with_plot=False)
    with pytest.raises(GeometricTwinUnavailable):
        build_geometric_plan(str(f), "p3")


def test_route_uses_geometric_twin_only_when_enabled(tmp_path, monkeypatch):
    f = tmp_path / "ok.dxf"
    _make_dxf(f)
    job = analyze_mod._new_job()
    plan, rep = analyze_mod._build_dxf_plan(job, f, SimpleNamespace(geometric_twin_enabled=True, vision_enabled=False))
    assert rep["mode"] == "dxf_geometric_twin"
    assert plan.plot.area.value == pytest.approx(270.0)


def test_route_falls_back_to_existing_extractor(tmp_path, monkeypatch):
    f = tmp_path / "ambiguous.dxf"
    _make_dxf(f, printed_area=None)
    sentinel = object()

    class _Fake:
        def extract(self, path, document_id):
            return SimpleNamespace(independent_cv=None, dimensions=[], text_evidence=[], warnings=[], sentinel=sentinel)

    monkeypatch.setattr(analyze_mod, "DXFHybridExtractor", _Fake)
    monkeypatch.setattr(analyze_mod, "build_normalized_plan", lambda extraction, plan_id: ("legacy-plan", extraction))
    job = analyze_mod._new_job()
    plan, rep = analyze_mod._build_dxf_plan(job, f, SimpleNamespace(geometric_twin_enabled=True, vision_enabled=False))
    assert plan[0] == "legacy-plan" and rep["mode"] == "dxf"


def test_route_default_is_existing_extractor(tmp_path, monkeypatch):
    f = tmp_path / "ok.dxf"
    _make_dxf(f)

    class _Fake:
        def extract(self, path, document_id):
            return SimpleNamespace(independent_cv=None, dimensions=[], text_evidence=[], warnings=[])

    monkeypatch.setattr(analyze_mod, "DXFHybridExtractor", _Fake)
    monkeypatch.setattr(analyze_mod, "build_normalized_plan", lambda extraction, plan_id: "legacy-plan")
    job = analyze_mod._new_job()
    plan, rep = analyze_mod._build_dxf_plan(job, f, SimpleNamespace(geometric_twin_enabled=False, vision_enabled=False))
    assert plan == "legacy-plan" and rep["mode"] == "dxf"
