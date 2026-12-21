"""End-to-end tests for the court-order module (synthetic sample orders only)."""
import datetime as dt
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

SAMPLES = Path(__file__).resolve().parents[1] / "backend" / "court_orders" / "samples"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("COURT_DB_PATH", str(tmp_path / "co.db"))
    from backend.app.main import app
    return TestClient(app)


def _upload(client, name):
    with open(SAMPLES / name, "rb") as f:
        return client.post("/api/court-orders/orders", files={"file": (name, f, "application/pdf")},
                           headers={"X-Actor": "tester"})


def test_upload_get_and_dedupe(client):
    r = _upload(client, "order_1_consider_representation.pdf")
    assert r.status_code == 200 and r.json()["created"] is True
    oid = r.json()["order_id"]
    again = _upload(client, "order_1_consider_representation.pdf").json()
    assert again["created"] is False and again["order_id"] == oid
    o = client.get(f"/api/court-orders/orders/{oid}").json()
    assert o["directions"] and all(d["verification"] == "UNVERIFIED" for d in o["directions"])
    assert "not legal advice" in o["notice"]


def test_receipt_date_recomputes_due_and_is_audited(client):
    oid = _upload(client, "order_1_consider_representation.pdf").json()["order_id"]
    o = client.get(f"/api/court-orders/orders/{oid}").json()
    rec = [d for d in o["directions"] if d["due"]["status"] == "NEEDS_RECEIPT_DATE"]
    assert rec and rec[0]["due"]["due_date"] is None
    r = client.patch(f"/api/court-orders/orders/{oid}/dates", json={"receipt_date": "2024-03-20"},
                     headers={"X-Actor": "officer1"})
    assert r.status_code == 200
    d = [x for x in r.json()["directions"] if x["id"] == rec[0]["id"]][0]
    assert d["due"]["status"] == "COMPUTED" and d["due"]["due_date"] == "2024-05-15"
    trail = client.get(f"/api/court-orders/audit?order_id={oid}").json()["audit"]
    assert any(a["action"] == "ORDER_DATE_SET" and a["actor"] == "officer1" for a in trail)


def test_verify_edit_validation(client):
    oid = _upload(client, "order_2_compensation.pdf").json()["order_id"]
    did = client.get(f"/api/court-orders/orders/{oid}").json()["directions"][0]["id"]
    assert client.patch(f"/api/court-orders/directions/{did}", json={"verification": "VERIFIED"}).status_code == 200
    assert client.patch(f"/api/court-orders/directions/{did}", json={"verification": "bogus"}).status_code == 400
    assert client.patch(f"/api/court-orders/directions/{did}", json={"trigger_date": "31-12-2024"}).status_code == 400
    assert client.patch("/api/court-orders/directions/99999", json={"notes": "x"}).status_code == 404
    d = client.patch(f"/api/court-orders/directions/{did}", json={"action_type": "OTHER_DIRECTION"}).json()
    assert d["verification"] == "EDITED"


def test_rejects_non_pdf_and_oversize(client, monkeypatch):
    r = client.post("/api/court-orders/orders", files={"file": ("a.pdf", b"hello", "application/pdf")})
    assert r.status_code == 400
    monkeypatch.setenv("COURT_MAX_UPLOAD_MB", "0")
    r = client.post("/api/court-orders/orders", files={"file": ("a.pdf", b"%PDF-1.4 x", "application/pdf")})
    assert r.status_code == 413


def test_dashboard_calendar_export_and_rejected_not_counted(client):
    oid = _upload(client, "order_2_compensation.pdf").json()["order_id"]
    dash = client.get("/api/court-orders/dashboard").json()
    assert dash["open_obligations"] >= 1
    cal = client.get("/api/court-orders/calendar?days=3650").json()
    assert cal["items"]
    csv = client.get("/api/court-orders/export.csv")
    assert csv.status_code == 200 and "case,direction_id" in csv.text
    for d in client.get(f"/api/court-orders/orders/{oid}").json()["directions"]:
        client.patch(f"/api/court-orders/directions/{d['id']}", json={"verification": "REJECTED"})
    assert client.get("/api/court-orders/dashboard").json()["open_obligations"] == 0


def test_existing_routes_still_work(client):
    assert client.get("/health").status_code == 200
    assert client.get("/").status_code == 200
