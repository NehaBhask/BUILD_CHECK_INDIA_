# BDA Court-Order Compliance Register (add-on module)

Addresses Government First Call 2, G2C/G2B PS 4: monitoring BDA's compliance with High Court orders in disposed-of cases.
Additive: new package `backend/court_orders/`, new page `frontend/court-orders/`, three lines in `backend/app/main.py`.
The BUILDCheck code is otherwise untouched; its test results are identical to before.

## What it does
1. Upload an order PDF (text or scanned; scans go through Tesseract OCR).
2. Reads case number, court, bench, parties, order date.
3. Finds the operative directions (sentence rules, no model needed), who must act, the action type, and the time limit.
4. Computes due dates by plain date arithmetic. A limit counted from "receipt of copy" has **no due date** until the Legal Cell enters the receipt date (only the earliest possible date is shown). "Within X weeks thereafter" waits for the earlier step.
5. Legal Cell verifies, edits or rejects each direction, assigns a wing/officer, sets compliance status, records court-extended dates.
6. Dashboard (by risk and wing), calendar with alerts at 14/7/3/1/0 days, CSV export, full audit trail.

## Safety rules built in
- Every direction starts UNVERIFIED. Nothing is legal advice.
- Dates and periods never come from a language model.
- Optional model plug-in (`DirectionProposer` in `grounding.py`): a proposal is kept only if its quote appears verbatim in the order; its deadline is re-read from that quote; it is marked LOW confidence.
- Risk score is additive with reasons shown; it ranks work, it does not predict contempt.
- Only extracted page text is stored (no raw PDF). Add India-hosted storage and access control before real use; no login is included.

## Settings (env)
`COURT_DB_PATH` (default `data/court_orders/court_orders.db`), `COURT_OCR_LANGS` (`eng`; `eng+kan` after `apt install tesseract-ocr-kan`), `COURT_MAX_UPLOAD_MB` (25), `COURT_ALERT_LEAD_DAYS` (`14,7,3,1,0`).
On Render the SQLite file needs a persistent disk mounted at the `data/` path, or it resets on every deploy.

## Evaluation
`python -m backend.court_orders.evaluate` scores extraction against `samples/*.gold.json`.
The three samples are **synthetic**, written by the same author as the extractor, so the 100% recall / precision on them shows the code works as designed, not how it performs on real orders. Before claiming accuracy, build a gold set from real (permitted) disposed-of orders.

## Known limits
- English only; Kannada text is detected and flagged for manual reading, not analysed.
- Rule-based reading will miss unusual phrasing and complex multi-step orders; that is what the verification screen and the optional model plug-in are for.
- Obligor "The respondent" with several respondents is kept as RESPONDENTS (treated as possibly BDA) rather than guessed.
- No integration with the CCMS/case-management systems yet.
