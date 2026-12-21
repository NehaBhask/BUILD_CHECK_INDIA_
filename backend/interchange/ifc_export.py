"""
IFC4 export of the site-level facts of a job.

Scope (deliberately narrow): there is no 3D geometry. The file carries the
semantic site-plan record, i.e. IfcProject > IfcSite > IfcBuilding (> storeys)
with standard property sets where buildingSMART defines one, a project-defined
`Pset_BuildCheck` for the rest, per-field evidence (confidence, source) and the
compliance outcome. It is not a generated BIM model.
"""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import ifcopenshell
import ifcopenshell.api
import ifcopenshell.util.element

from backend.interchange.exchange_json import plan_fields
from backend.standards.field_map import CUSTOM_PSET, FIELD_STANDARD_MAP, from_ifc_value, to_ifc_value

EVIDENCE_PSET = "Pset_BuildCheck_Evidence"
COMPLIANCE_PSET = "Pset_BuildCheck_Compliance"
_MAX_STOREYS = 60


def _api(api_name: str, model, **kw):
    return ifcopenshell.api.run(api_name, model, **kw)


def _safe(s: str) -> str:
    return s.replace(".", "_")


def export_ifc(report: dict[str, Any], job_id: str, path: str | Path) -> Path:
    path = Path(path)
    model = ifcopenshell.api.run("project.create_file", version="IFC4")
    project = _api("root.create_entity", model, ifc_class="IfcProject", name=f"BUILDCheck {job_id}")
    _api("unit.assign_unit", model)  # SI: metres, square metres
    site = _api("root.create_entity", model, ifc_class="IfcSite", name="Plot")
    building = _api("root.create_entity", model, ifc_class="IfcBuilding", name="Building")
    _api("aggregate.assign_object", model, products=[site], relating_object=project)
    _api("aggregate.assign_object", model, products=[building], relating_object=site)
    entities = {"IfcSite": site, "IfcBuilding": building}

    psets: dict[tuple[str, str], dict[str, Any]] = {}
    evidence: dict[str, dict[str, Any]] = {"IfcSite": {}, "IfcBuilding": {}}
    floor_count = None
    for f in plan_fields(report.get("plan") or {}):
        std = FIELD_STANDARD_MAP[f["path"]]
        ent, key = std["ifc_entity"], _safe(f["path"])
        level = f["confidence"]["level"]
        evidence[ent][f"{key}__confidence"] = level
        if f["confidence"].get("score") is not None:
            evidence[ent][f"{key}__score"] = float(f["confidence"]["score"])
        if f.get("source"):
            evidence[ent][f"{key}__source"] = str(f["source"])[:200]
        # Only write a value when the engine has one; LOW values are exported
        # with their LOW label rather than withheld, so consumers can gate.
        if f["value"] is None or level in ("MISSING", "CONFLICTING"):
            continue
        psets.setdefault((ent, std["pset"]), {})[std["property"]] = to_ifc_value(f["path"], f["value"])
        if f["path"] == "building.floor_count":
            floor_count = int(f["value"])

    for (ent, pset_name), props in psets.items():
        pset = _api("pset.add_pset", model, product=entities[ent], name=pset_name)
        _api("pset.edit_pset", model, pset=pset, properties=props)
    for ent, props in evidence.items():
        if props:
            pset = _api("pset.add_pset", model, product=entities[ent], name=EVIDENCE_PSET)
            _api("pset.edit_pset", model, pset=pset, properties=props)

    comp = report.get("compliance") or {}
    cprops: dict[str, Any] = {"OverallStatus": str(comp.get("overall_status")),
                              "Advisory": True}
    for k, v in (comp.get("counts") or {}).items():
        cprops[f"Count_{k}"] = int(v)
    tri = report.get("triage") or {}
    for k, v in (tri.get("counts") or {}).items():
        cprops[f"Triage_{k}"] = int(v)
    pset = _api("pset.add_pset", model, product=building, name=COMPLIANCE_PSET)
    _api("pset.edit_pset", model, pset=pset, properties=cprops)

    if floor_count and 0 < floor_count <= _MAX_STOREYS:
        for i in range(floor_count):
            st = _api("root.create_entity", model, ifc_class="IfcBuildingStorey", name=f"Storey {i + 1}")
            _api("aggregate.assign_object", model, products=[st], relating_object=building)

    path.parent.mkdir(parents=True, exist_ok=True)
    model.write(str(path))
    return path


def export_ifc_bytes(report: dict[str, Any], job_id: str) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        p = export_ifc(report, job_id, Path(d) / "out.ifc")
        return p.read_bytes()


def read_ifc_fields(path: str | Path) -> dict[str, dict[str, Any]]:
    """Read a BUILDCheck IFC back into {field_path: {value, confidence}} (round-trip check)."""
    model = ifcopenshell.open(str(path))
    by_class = {"IfcSite": model.by_type("IfcSite"), "IfcBuilding": model.by_type("IfcBuilding")}
    out: dict[str, dict[str, Any]] = {}
    for fpath, std in FIELD_STANDARD_MAP.items():
        ents = by_class[std["ifc_entity"]]
        if not ents:
            continue
        psets = ifcopenshell.util.element.get_psets(ents[0])
        raw = (psets.get(std["pset"]) or {}).get(std["property"])
        ev = psets.get(EVIDENCE_PSET) or {}
        out[fpath] = {
            "value": from_ifc_value(fpath, raw),
            "confidence": ev.get(f"{_safe(fpath)}__confidence"),
        }
    return out
