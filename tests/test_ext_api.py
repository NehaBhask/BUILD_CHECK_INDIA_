from __future__ import annotations

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.routes import analyze
from backend.standards.validate import validate_exchange
from tests.conftest import make_value_field
from tests.ext_helpers import make_report


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.mis.db.default_path", lambda: tmp_path / "api.db")
    # Reviewer edits also log to the corpus corrections file (existing behaviour); keep that out of the repo.
    monkeypatch.setattr("backend.corpus.corrections.record_correction", lambda **kw: None)
    with analyze._JOBS_LOCK:
        analyze._JOBS.clear()
    return TestClient(create_app())


def _finish(job_id, plan):
    rep = make_report(plan)
    with analyze._JOBS_LOCK:
        analyze._JOBS[job_id] = {"id": job_id, "status": "running", "created_at": "2026-12-20T00:00:00+00:00",
                                 "log": [], "result": None, "error": None, "source_paths": {}}
    # Same hook calls, in the same order, as the tail of analyze._finish_job.
    from backend.app import hooks
    hooks.enrich_report(rep)
    with analyze._JOBS_LOCK:
        analyze._JOBS[job_id].update(status="done", result=rep)
    hooks.after_job(job_id, rep, "2026-12-20T00:00:00+00:00")
    return rep


def test_end_to_end_triage_exports_mis_and_twin(client, sample_normalized_plan):
    sample_normalized_plan.setbacks.rear = make_value_field(1.0)
    _finish("job1", sample_normalized_plan)

    t = client.get("/api/jobs/job1/triage").json()
    assert t["checked_rules"] > 0 and "queue" in t

    doc = client.get("/api/jobs/job1/export.json").json()
    assert validate_exchange(doc) == [] and doc["twin"]["twin_id"] == "job1"

    ifc = client.get("/api/jobs/job1/export.ifc")
    assert ifc.status_code == 200 and ifc.content.startswith(b"ISO-10303-21")

    bcf = client.get("/api/jobs/job1/export.bcf")
    assert "bcf.version" in zipfile.ZipFile(io.BytesIO(bcf.content)).namelist()

    assert client.get("/api/mis/summary").json()["submissions"] == 1
    assert client.get("/api/mis/export.csv").text.startswith("job_id,")
    assert client.get("/api/twins/job1").json()["versions"][0]["version"] == 1
    assert client.get("/api/twins/job1/export.ifc").status_code == 200
    assert client.get("/api/standards/field-map").json()["fields"]["coverage"]["property"] == "SiteCoverageRatio"


def test_reviewer_edit_creates_twin_version_and_diff(client, sample_normalized_plan):
    sample_normalized_plan.setbacks.rear = make_value_field(1.0)
    _finish("job2", sample_normalized_plan)
    r = client.post("/api/jobs/job2/edit", json={"updates": {"setbacks.rear": {"value": 2.5}}, "reviewer": "rev1"})
    assert r.status_code == 200 and "triage" in r.json()
    hist = client.get("/api/twins/job2").json()["versions"]
    assert [v["version"] for v in hist] == [1, 2] and hist[1]["trigger"] == "reviewer_edit"
    d = client.get("/api/twins/job2/diff", params={"from": 1, "to": 2}).json()
    assert any(f["path"] == "setbacks.rear" for f in d["fields"])
    ev = [e["event"] for e in client.get("/api/jobs/job2/audit").json()["events"]]
    assert "reviewer_edit" in ev and "twin_state_added" in ev


def test_whatif_endpoint_validates_and_does_not_persist(client, sample_normalized_plan):
    _finish("job3", sample_normalized_plan)
    ok = client.post("/api/twins/job3/whatif", json={"updates": {"setbacks.rear": {"value": 4.0}}})
    assert ok.status_code == 200 and ok.json()["persisted"] is False
    bad = client.post("/api/twins/job3/whatif", json={"updates": {"setbacks.rear": {"value": -1}}})
    assert bad.status_code == 400
    assert len(client.get("/api/twins/job3").json()["versions"]) == 1


def test_attach_resubmission_as_next_twin_version(client, sample_normalized_plan):
    sample_normalized_plan.setbacks.rear = make_value_field(1.0)
    _finish("a1", sample_normalized_plan)
    sample_normalized_plan.setbacks.rear = make_value_field(3.0)
    _finish("a2", sample_normalized_plan)
    res = client.post("/api/twins/a1/attach/a2", json={"actor": "applicant", "note": "revised drawing"}).json()
    assert res["version"] == 2 and res["created"] is True
    assert client.get("/api/twins/a1").json()["versions"][1]["trigger"] == "resubmission"
    assert client.post("/api/twins/missing/attach/a2", json={}).status_code == 404


def test_unknown_or_unfinished_job_is_404(client):
    assert client.get("/api/jobs/nope/triage").status_code == 404
    assert client.get("/api/jobs/nope/export.ifc").status_code == 404
