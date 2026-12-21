import datetime as dt
from backend.court_orders.deadlines import compute_due, parse_deadline
from backend.court_orders import risk
from backend.court_orders.grounding import gate_proposals
from backend.court_orders.evaluate import evaluate

OD = "2024-03-12"


def due(sentence, **kw):
    return compute_due(parse_deadline(sentence), OD, **kw)


def test_receipt_limit_needs_receipt_date_then_computes():
    a = due("within eight weeks from the date of receipt of a copy of this order")
    assert a.status == "NEEDS_RECEIPT_DATE" and a.due_date is None and a.earliest_due_date == "2024-05-07"
    b = due("within eight weeks from the date of receipt of a copy of this order", receipt_date="2024-03-20")
    assert b.status == "COMPUTED" and b.due_date == "2024-05-15"


def test_order_date_months_and_absolute_and_soft():
    assert due("within three months from today").due_date == "2024-06-12"
    assert due("on or before 30.11.2023").due_date == "2023-11-30"
    assert due("expeditiously").status == "NO_FIXED_DEADLINE"


def test_previous_step_never_guessed():
    assert due("within two weeks thereafter").status == "DEPENDS_ON_PREVIOUS_STEP"
    assert due("within two weeks thereafter", trigger_date="2024-04-01").due_date == "2024-04-15"


def test_representation_gives_no_false_earliest_bound():
    r = due("within 4 weeks from the date of the representation")
    assert r.status == "NEEDS_TRIGGER_DATE" and r.earliest_due_date is None


def test_llm_proposer_cannot_invent_directions():
    from pathlib import Path
    from backend.court_orders.pipeline import process_pdf
    pdf = (Path(__file__).resolve().parents[1] / "backend/court_orders/samples/order_2_compensation.pdf").read_bytes()
    base = process_pdf(pdf)

    class Fake:
        def propose(self, text):
            return [{"quote": "The BDA shall immediately demolish every building in the layout and pay one crore."}]

    r = process_pdf(pdf, proposer=Fake())
    assert len(r["directions"]) == len(base["directions"])
    assert r["rejected_proposals"] and "not found verbatim" in r["rejected_proposals"][0]["reason"]


def test_risk_bands_and_closed():
    d = {"verification": "VERIFIED", "bda_action_required": True, "compliance_status": "PENDING",
         "action_type": "PAY_COMPENSATION", "due": {"status": "COMPUTED", "due_date": "2024-01-01"}}
    r = risk.assess(d, dt.date(2024, 2, 1))
    assert r["band"] == "HIGH" and r["days_to_due"] < 0
    d["compliance_status"] = "COMPLIED"
    assert risk.assess(d, dt.date(2024, 2, 1))["band"] == "NONE"
    d.update(compliance_status="PENDING", bda_action_required=False)
    assert risk.assess(d)["band"] == "NONE"


def test_gold_recall_on_synthetic_samples():
    r = evaluate()
    assert r["recall"] == 1.0 and r["field_accuracy"]["period"] == 1.0
    assert r["precision"] >= 0.9
