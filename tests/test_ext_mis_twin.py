from __future__ import annotations

import copy

import pytest

from backend.app import hooks
from backend.mis import connect, export_csv, record_edit, record_job, summary
from backend.mis.store import list_audit
from backend.schemas.enums import ConfidenceLevel
from backend.twin import append_state, diff_states, get_history, get_state, list_twins, what_if
from tests.conftest import make_value_field
from tests.ext_helpers import make_report


@pytest.fixture
def db(tmp_path):
    with connect(tmp_path / "t.db") as conn:
        yield conn


def _report(plan):
    r = make_report(plan)
    hooks.enrich_report(r)
    return r


def test_register_counts_and_privacy(db, sample_normalized_plan):
    rep = _report(sample_normalized_plan)
    rep["pipeline"]["source_pdf"] = "OWNER_NAME_plot_12.pdf"
    record_job(db, "j1", rep)
    row = dict(db.execute("SELECT * FROM submissions").fetchone())
    assert "OWNER" not in str(row) and len(row["source_ref"]) == 12  # file name is hashed, never stored
    s = summary(db)
    assert s["submissions"] == 1
    assert s["checks"]["total_applicable"] == rep["triage"]["checked_rules"]
    assert sum(s["risk_quadrants"].values()) == rep["triage"]["checked_rules"]
    assert "job_id" in export_csv(db).splitlines()[0]


def test_record_job_is_idempotent(db, sample_normalized_plan):
    rep = _report(sample_normalized_plan)
    record_job(db, "j1", rep)
    record_job(db, "j1", rep)
    assert db.execute("SELECT COUNT(*) c FROM submissions").fetchone()["c"] == 1
    n = rep["triage"]["checked_rules"]
    assert db.execute("SELECT COUNT(*) c FROM rule_outcomes").fetchone()["c"] == n


def test_edit_updates_register_and_audit_trail(db, sample_normalized_plan):
    rep = _report(sample_normalized_plan)
    record_job(db, "j1", rep)
    rep2 = copy.deepcopy(rep)
    rep2["compliance"]["overall_status"] = "PASS"
    record_edit(db, "j1", rep2, "rev1", ["setbacks.rear"], "checked on drawing")
    s = summary(db)
    assert s["revision_loop"]["edited_submissions"] == 1
    events = [e["event"] for e in list_audit(db, "j1")]
    assert events == ["analysis_completed", "reviewer_edit"]


def test_twin_versions_only_when_engine_visible_content_changes(db, sample_normalized_plan):
    rep = _report(sample_normalized_plan)
    assert append_state(db, "t1", rep, "extraction", job_id="j1") == {"twin_id": "t1", "version": 1, "created": True}
    again = append_state(db, "t1", rep, "reviewer_edit")
    assert again["created"] is False and again["version"] == 1
    sample_normalized_plan.setbacks.rear = make_value_field(2.5)
    rep2 = _report(sample_normalized_plan)
    assert append_state(db, "t1", rep2, "reviewer_edit", actor="a")["version"] == 2
    assert [v["version"] for v in get_history(db, "t1")] == [1, 2]
    assert list_twins(db)[0]["versions"] == 2


def test_twin_diff_reports_field_and_rule_changes(db, sample_normalized_plan):
    sample_normalized_plan.setbacks.rear = make_value_field(1.0)
    append_state(db, "t1", _report(sample_normalized_plan), "extraction")
    sample_normalized_plan.setbacks.rear = make_value_field(2.5)
    append_state(db, "t1", _report(sample_normalized_plan), "reviewer_edit")
    d = diff_states(get_state(db, "t1", 1), get_state(db, "t1", 2))
    f = next(x for x in d["fields"] if x["path"] == "setbacks.rear")
    assert f["delta"] == pytest.approx(1.5)
    assert d["summary"]["fail_to_pass"] >= 1 and d["summary"]["pass_to_fail"] == 0


def test_what_if_does_not_persist_and_matches_a_real_edit(db, sample_normalized_plan):
    from backend.app.routes.analyze import _set_plan_value

    sample_normalized_plan.setbacks.rear = make_value_field(1.0)
    append_state(db, "t1", _report(sample_normalized_plan), "extraction")
    state = get_state(db, "t1")
    res = what_if(state, {"setbacks.rear": {"value": 2.5}}, _set_plan_value)
    assert res["persisted"] is False and res["baseline_version"] == 1
    assert len(get_history(db, "t1")) == 1  # nothing written
    # same engine, same setter: scenario outcome equals the outcome of really making the edit
    _set_plan_value(sample_normalized_plan, "setbacks.rear", {"value": 2.5})
    real = _report(sample_normalized_plan)
    assert res["overall_status"] == real["compliance"]["overall_status"]
    assert res["counts"] == real["compliance"]["counts"]


def test_what_if_rejects_invalid_edits_like_the_real_endpoint(db, sample_normalized_plan):
    from backend.app.routes.analyze import _set_plan_value

    append_state(db, "t1", _report(sample_normalized_plan), "extraction")
    with pytest.raises(ValueError):
        what_if(get_state(db, "t1"), {"setbacks.rear": {"value": -3}}, _set_plan_value)
