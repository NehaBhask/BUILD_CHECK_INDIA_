"""
Generate SYNTHETIC High Court orders (invented parties, invented case numbers)
for demos and tests of backend/court_orders. They imitate common wording only.
They are NOT real orders and say so in the footer. Replace with real, public
orders (and gold annotations) for any genuine evaluation.

    python scripts/make_synthetic_court_orders.py backend/court_orders/samples
"""
from __future__ import annotations

import io
import json
import sys
import textwrap
from pathlib import Path

import pymupdf

FOOT = "SYNTHETIC SAMPLE - invented for software testing; not a real court order."

ORDER_1 = """IN THE HIGH COURT OF KARNATAKA AT BENGALURU
DATED THIS THE 12TH DAY OF MARCH, 2024
BEFORE
THE HON'BLE MR. JUSTICE A B SAMPLE
WRIT PETITION NO. 11111 OF 2023 (LB-BDA)
BETWEEN:
SRI RAMESH KUMAR S/O LATE KRISHNA ...PETITIONER
AND:
1. BANGALORE DEVELOPMENT AUTHORITY
T CHOWDAIAH ROAD, KUMARA PARK WEST, BENGALURU ...RESPONDENTS
THIS PETITION IS FILED UNDER ARTICLES 226 AND 227 OF THE CONSTITUTION OF INDIA.
ORDER
1. The petitioner is before this Court seeking a writ of mandamus directing the respondents to consider his representation dated 05.01.2023 regarding allotment of an alternative site in lieu of Sy.No.45/2 of Kengeri Village.
2. Learned counsel for the petitioner submits that the respondents shall consider the representation since the land was acquired in 1989.
3. Learned counsel for the respondent-BDA does not oppose the prayer.
4. Section 27 of the Bangalore Development Authority Act, 1976 provides that the Authority shall have the power to withdraw from acquisition.
5. In view of the above, the writ petition is disposed of with the following directions:
(i) The respondent-BDA is directed to consider the representation of the petitioner dated 05.01.2023 in accordance with law, after affording an opportunity of hearing to the petitioner, within a period of eight (8) weeks from the date of receipt of a certified copy of this order.
(ii) The respondent-BDA shall communicate the decision to the petitioner. This exercise shall be completed within two weeks thereafter.
(iii) The petitioner shall furnish a copy of the title documents to the respondent-BDA within two weeks from today.
(iv) Liberty is reserved to the petitioner to approach this Court if his grievance is not redressed.
Sd/-
JUDGE
"""

ORDER_2 = """IN THE HIGH COURT OF KARNATAKA AT BENGALURU
DATED THIS THE 3RD DAY OF JULY, 2024
BEFORE
THE HON'BLE MRS. JUSTICE C D EXAMPLE
W.P.NO.22222/2022 (LA-BDA)
BETWEEN:
SMT. LAKSHMI DEVI ...PETITIONER
AND:
THE BANGALORE DEVELOPMENT AUTHORITY AND OTHERS ...RESPONDENTS
ORDER
The petitioner challenges the compensation determined for Site No.17 formed in Arkavathy Layout. By order dated 14.02.2019 in W.P.No.999/2018, this Court observed that the respondents shall re-determine the compensation.
The respondents have not complied with the earlier order. Accordingly, the following:
The respondent No.1 is hereby directed to re-determine the compensation payable to the petitioner for Site No.17 in Arkavathy Layout within three months from the date of this order.
The BDA shall pay the enhanced compensation, if any, within four weeks thereafter.
The BDA shall not dispossess the petitioner from the said site till the compensation is paid.
Writ petition is disposed of.
"""

ORDER_3 = """IN THE HIGH COURT OF KARNATAKA AT BENGALURU
DATED: 21.09.2023
BEFORE THE HON'BLE MR. JUSTICE E F MODEL
WRIT PETITION NO. 33333 OF 2021
BETWEEN:
M/S SAMPLE BUILDERS ...PETITIONER
AND:
BANGALORE DEVELOPMENT AUTHORITY ...RESPONDENT
ORDER
Heard learned counsel for the parties.
The petitioner prays that the respondent be directed to issue the khata certificate for Site No.88, Nagarbhavi Layout.
In the result, the following:
The writ petition is allowed. The respondent shall issue the khata certificate in respect of Site No.88 in Nagarbhavi Layout to the petitioner forthwith and not later than 30.11.2023.
The Commissioner, BDA, shall file an affidavit of compliance before the Registry within six weeks from the date of production of a certified copy of this order.
The Deputy Commissioner is directed to forward the revenue records to the respondent within two weeks from the date of receipt of a copy of this order.
"""


def _pdf_text(text: str) -> bytes:
    doc = pymupdf.open()
    lines: list[str] = []
    for para in text.strip().split("\n"):
        lines.extend(textwrap.wrap(para, 92) or [""])
    per_page = 48
    for i in range(0, len(lines), per_page):
        page = doc.new_page()
        y = 60
        for ln in lines[i:i + per_page]:
            page.insert_text((50, y), ln, fontsize=10, fontname="helv")
            y += 14
        page.insert_text((50, 810), FOOT, fontsize=7, fontname="helv")
    return doc.tobytes()


def _pdf_scanned(text: str) -> bytes:
    """Image-only PDF (no text layer) to exercise the OCR fallback."""
    src = pymupdf.open(stream=_pdf_text(text), filetype="pdf")
    out = pymupdf.open()
    for p in src:
        pix = p.get_pixmap(dpi=200)
        page = out.new_page(width=p.rect.width, height=p.rect.height)
        page.insert_image(page.rect, stream=pix.tobytes("png"))
    return out.tobytes()


GOLD = {
    "order_1_consider_representation": {"case": "WP 11111/2023", "order_date": "2024-03-12", "directions": [
        {"quote_contains": "directed to consider the representation of the petitioner dated 05.01.2023", "action_type": "CONSIDER_REPRESENTATION", "obligor": "BDA", "duration_n": 8, "duration_unit": "weeks", "trigger": "receipt"},
        {"quote_contains": "shall communicate the decision to the petitioner", "obligor": "BDA", "duration_n": 2, "duration_unit": "weeks", "trigger": "previous_step"}]},
    "order_2_compensation": {"case": "WP 22222/2022", "order_date": "2024-07-03", "directions": [
        {"quote_contains": "directed to re-determine the compensation", "action_type": "PAY_COMPENSATION", "obligor": "RESPONDENTS", "duration_n": 3, "duration_unit": "months", "trigger": "order_date"},
        {"quote_contains": "shall pay the enhanced compensation", "action_type": "PAY_COMPENSATION", "obligor": "BDA", "duration_n": 4, "duration_unit": "weeks", "trigger": "previous_step"},
        {"quote_contains": "shall not dispossess the petitioner", "action_type": "REFRAIN_FROM_ACTION", "obligor": "BDA"}]},
    "order_3_scanned_khata": {"case": "WP 33333/2021", "order_date": "2023-09-21", "directions": [
        {"quote_contains": "shall issue the khata certificate", "action_type": "ISSUE_OR_EXECUTE_DOCUMENT", "obligor": "BDA"},
        {"quote_contains": "shall file an affidavit of compliance", "action_type": "FILE_REPORT_OR_AFFIDAVIT", "obligor": "BDA", "duration_n": 6, "duration_unit": "weeks", "trigger": "receipt"}]},
}


def main(outdir: str) -> None:
    d = Path(outdir)
    d.mkdir(parents=True, exist_ok=True)
    files = {
        "order_1_consider_representation": _pdf_text(ORDER_1),
        "order_2_compensation": _pdf_text(ORDER_2),
        "order_3_scanned_khata": _pdf_scanned(ORDER_3),
    }
    for name, data in files.items():
        (d / f"{name}.pdf").write_bytes(data)
        (d / f"{name}.gold.json").write_text(json.dumps(GOLD[name], indent=2))
    print(f"wrote {len(files)} synthetic orders + gold files to {d}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "backend/court_orders/samples")
