"""
Mapping of the 18 allow-listed rule fields to the IFC4 property vocabulary.

`kind == "standard"`  : an existing buildingSMART property/quantity.
`kind == "custom"`    : no standard property exists; exported under the
                        project-defined set `Pset_BuildCheck`.

IMPORTANT: standard property names below must be verified against the target
IFC schema release (IFC4 ADD2 TC1 / IFC4.3) before the mapping is cited as
conformant. Setbacks, road width and plot dimensions have no standard
property; that gap is itself a finding worth reporting.
"""
from __future__ import annotations

from typing import Any, Optional

STANDARD_MAP_VERSION = "ifc-map/0.1-unverified"

CUSTOM_PSET = "Pset_BuildCheck"


def _std(entity, pset, prop, unit, scale=1.0, ifc_type="IfcReal"):
    return {"kind": "standard", "ifc_entity": entity, "pset": pset, "property": prop,
            "unit": unit, "scale": scale, "ifc_type": ifc_type}


def _custom(entity, prop, unit, ifc_type="IfcReal"):
    return {"kind": "custom", "ifc_entity": entity, "pset": CUSTOM_PSET, "property": prop,
            "unit": unit, "scale": 1.0, "ifc_type": ifc_type}


FIELD_STANDARD_MAP: dict[str, dict[str, Any]] = {
    "plot.area": _std("IfcSite", "Pset_SiteCommon", "TotalArea", "m2"),
    "plot.width": _custom("IfcSite", "PlotWidth", "m"),
    "plot.depth": _custom("IfcSite", "PlotDepth", "m"),
    "coverage": _std("IfcSite", "Pset_SiteCommon", "SiteCoverageRatio", "ratio", scale=0.01),  # % -> ratio
    "far": _std("IfcSite", "Pset_SiteCommon", "FloorAreaRatio", "ratio"),
    "road.width": _custom("IfcSite", "RoadWidth", "m"),
    "development_area": _custom("IfcSite", "DevelopmentArea", "class", "IfcLabel"),
    "building.width": _custom("IfcBuilding", "BuildingWidth", "m"),
    "building.depth": _custom("IfcBuilding", "BuildingDepth", "m"),
    "building.footprint_area": _std("IfcBuilding", "Qto_BuildingBaseQuantities", "FootprintArea", "m2"),
    "building.floor_count": _std("IfcBuilding", "Pset_BuildingCommon", "NumberOfStoreys", "count", ifc_type="IfcInteger"),
    "building_use": _std("IfcBuilding", "Pset_BuildingCommon", "OccupancyType", "class", ifc_type="IfcLabel"),
    "building_height_estimated": _std("IfcBuilding", "Qto_BuildingBaseQuantities", "Height", "m"),
    "building_height_excluding_stilt": _custom("IfcBuilding", "HeightExcludingStilt", "m"),
    "setbacks.front": _custom("IfcSite", "SetbackFront", "m"),
    "setbacks.rear": _custom("IfcSite", "SetbackRear", "m"),
    "setbacks.left": _custom("IfcSite", "SetbackLeft", "m"),
    "setbacks.right": _custom("IfcSite", "SetbackRight", "m"),
}


def standard_for(field: str) -> Optional[dict[str, Any]]:
    return FIELD_STANDARD_MAP.get(field)


def to_ifc_value(field: str, value: Any) -> Any:
    """Convert a canonical BUILDCheck value to the unit of its IFC property."""
    m = FIELD_STANDARD_MAP.get(field)
    if m is None or value is None:
        return value
    if m["ifc_type"] == "IfcInteger":
        return int(value)
    if m["ifc_type"] == "IfcLabel":
        return str(value)
    return float(value) * m["scale"]


def from_ifc_value(field: str, value: Any) -> Any:
    m = FIELD_STANDARD_MAP.get(field)
    if m is None or value is None:
        return value
    if m["ifc_type"] in ("IfcInteger", "IfcLabel"):
        return value
    return float(value) / m["scale"]
