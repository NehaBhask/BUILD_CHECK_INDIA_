from __future__ import annotations

from pathlib import Path

import pytest

from backend.rase.schema import FIELD_PATHS
from backend.standards import FIELD_STANDARD_MAP, from_ifc_value, to_ifc_value
from backend.standards.validate import validate_exchange, validate_ruleset

RULES = Path(__file__).resolve().parents[1] / "data" / "runtime_rules"


def test_map_covers_exactly_the_allow_listed_fields():
    assert set(FIELD_STANDARD_MAP) == set(FIELD_PATHS)


@pytest.mark.parametrize("municipality", ["BBMP", "PMC_DEMO"])
def test_shipped_rulesets_conform_to_schema(municipality):
    assert validate_ruleset(RULES / municipality / "rules.json") == []


def test_schema_rejects_a_malformed_rule(tmp_path):
    p = tmp_path / "rules.json"
    p.write_text('[{"rule_id": "bad id", "municipality": "x", "description": "d", "status": "ACTIVE"}]')
    assert validate_ruleset(p)


def test_duplicate_active_rule_ids_are_reported(tmp_path):
    rule = ('{"rule_id":"a","municipality":"X","description":"long enough","threshold":{"field":"far","op":"<=","value":2},'
            '"status":"ACTIVE","version":"1"}')
    p = tmp_path / "rules.json"
    p.write_text(f"[{rule},{rule}]")
    assert "duplicate ACTIVE rule_id" in validate_ruleset(p)


def test_unit_conversion_round_trip_for_coverage_percent():
    assert to_ifc_value("coverage", 58.3) == pytest.approx(0.583)
    assert from_ifc_value("coverage", to_ifc_value("coverage", 58.3)) == pytest.approx(58.3)
    assert to_ifc_value("building.floor_count", 3.0) == 3


def test_exchange_schema_rejects_missing_sections():
    assert validate_exchange({"schema_version": "buildcheck-exchange/1.0"})
