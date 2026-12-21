"""Schema validation for rulesets and exchange documents (also a CLI)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import jsonschema

_DIR = Path(__file__).resolve().parent


def _schema(name: str) -> dict[str, Any]:
    return json.loads((_DIR / name).read_text(encoding="utf-8"))


def validate_ruleset(path: str | Path) -> list[str]:
    """Return a list of human-readable schema violations (empty = valid)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(_schema("rule.schema.json"))
    errors = [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in validator.iter_errors(data)]
    ids = [r.get("rule_id") for r in data if isinstance(r, dict) and r.get("status") == "ACTIVE"]
    if len(ids) != len(set(ids)):
        errors.append("duplicate ACTIVE rule_id")
    return errors


def validate_exchange(doc: dict[str, Any]) -> list[str]:
    validator = jsonschema.Draft7Validator(_schema("exchange.schema.json"))
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in validator.iter_errors(doc)]


if __name__ == "__main__":  # python -m backend.standards.validate data/runtime_rules/BBMP/rules.json
    bad = 0
    for p in sys.argv[1:]:
        errs = validate_ruleset(p)
        print(f"{p}: {'OK' if not errs else str(len(errs)) + ' problem(s)'}")
        for e in errs[:20]:
            print("  -", e)
        bad += bool(errs)
    sys.exit(1 if bad else 0)
