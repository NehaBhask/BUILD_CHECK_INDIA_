from __future__ import annotations

import io
import zipfile
from xml.etree import ElementTree as ET

import pytest

from backend.app import hooks
from backend.interchange import build_exchange_document, export_bcf, export_ifc, plan_fields, read_ifc_fields
from backend.schemas.enums import ConfidenceLevel
from backend.standards.validate import validate_exchange
from tests.conftest import make_value_field
from tests.ext_helpers import make_report


@pytest.fixture
def report(sample_normalized_plan):
    p = sample_normalized_plan
    p.setbacks.rear = make_value_field(1.45)
    p.setbacks.left = make_value_field(1.2, level=ConfidenceLevel.LOW)
    from backend.schemas.evidence import ValueField
    fc = make_value_field(3.0)
    p.building.floor_count = ValueField[int](value=3, confidence=fc.confidence, source="t")
    rep = make_report(p)
    hooks.enrich_report(rep)
    return rep


def test_exchange_document_validates_and_covers_all_18_fields(report):
    doc = build_exchange_document(report, "job1")
    assert validate_exchange(doc) == []
    assert len(doc["fields"]) == 18
    assert all(r["status"] != "NOT_APPLICABLE" for r in doc["compliance"]["rule_results"])


def test_absent_fields_are_exported_as_missing_not_omitted(report):
    by = {f["path"]: f for f in plan_fields(report["plan"])}
    assert by["building_height_estimated"]["confidence"]["level"] == "MISSING"


def test_ifc_round_trip_preserves_values_and_confidence(report, tmp_path):
    path = export_ifc(report, "job1", tmp_path / "a.ifc")
    back = read_ifc_fields(path)
    original = {f["path"]: f for f in plan_fields(report["plan"])}
    checked = 0
    for p, f in original.items():
        if f["value"] is None or f["confidence"]["level"] in ("MISSING", "CONFLICTING"):
            continue
        assert back[p]["value"] == pytest.approx(f["value"]), p
        assert back[p]["confidence"] == f["confidence"]["level"], p
        checked += 1
    assert checked >= 12
    assert back["setbacks.left"]["confidence"] == "LOW"  # LOW is exported with its label, so consumers can gate


def test_ifc_contains_storeys_and_compliance_pset(report, tmp_path):
    import ifcopenshell
    import ifcopenshell.util.element as el

    m = ifcopenshell.open(str(export_ifc(report, "job1", tmp_path / "b.ifc")))
    assert len(m.by_type("IfcBuildingStorey")) == 3
    ps = el.get_psets(m.by_type("IfcBuilding")[0])
    assert ps["Pset_BuildCheck_Compliance"]["OverallStatus"] == report["compliance"]["overall_status"]
    assert ps["Pset_BuildCheck_Compliance"]["Advisory"] is True


def test_bcf_has_one_topic_per_queue_item_and_is_wellformed(report):
    z = zipfile.ZipFile(io.BytesIO(export_bcf(report, "job1")))
    names = z.namelist()
    assert "bcf.version" in names and "project.bcfp" in names
    topics = [n for n in names if n.endswith("markup.bcf")]
    fails = [r for r in report["compliance"]["rule_results"] if r["status"] == "FAIL"]
    queued = {q["rule_id"] for q in report["triage"]["queue"]}
    assert len(topics) == len(queued) + len([f for f in fails if f["rule_id"] not in queued])
    for t in topics:
        root = ET.fromstring(z.read(t))
        assert root.find("Topic").get("Guid")
