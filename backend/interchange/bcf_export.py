"""BCF 2.1 (zip of markup files) with one topic per item a human must look at.

Topics are created for every FAIL and for every triage queue item (Q2/Q3/Q4).
No viewpoints/snapshots: the issues concern a 2D site plan, not a 3D model.
"""
from __future__ import annotations

import io
import uuid
import zipfile
from datetime import datetime, timezone
from typing import Any
from xml.etree import ElementTree as ET

_PRIORITY = {"Q4_EXPERT_REVIEW": "Critical", "Q2_CONFIRM_VERDICT": "Major", "Q3_LIGHT_REVIEW": "Minor"}
_NS = {"xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance", "xmlns:xsd": "http://www.w3.org/2001/XMLSchema"}


def _topic_xml(guid: str, title: str, ttype: str, status: str, priority: str, desc: str, author: str, now: str) -> bytes:
    root = ET.Element("Markup", _NS)
    ET.SubElement(root, "Header")
    t = ET.SubElement(root, "Topic", {"Guid": guid, "TopicType": ttype, "TopicStatus": status})
    ET.SubElement(t, "Title").text = title
    ET.SubElement(t, "Priority").text = priority
    ET.SubElement(t, "CreationDate").text = now
    ET.SubElement(t, "CreationAuthor").text = author
    ET.SubElement(t, "Description").text = desc
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def build_topics(report: dict[str, Any]) -> list[dict[str, str]]:
    comp = (report.get("compliance") or {}).get("rule_results", [])
    by_id = {r.get("rule_id"): r for r in comp}
    tri = (report.get("triage") or {}).get("queue", [])
    topics, seen = [], set()
    for item in tri:
        r = by_id.get(item["rule_id"], {})
        seen.add(item["rule_id"])
        topics.append({
            "key": item["rule_id"],
            "title": f"[{item['status']}] {item['field']}: {item.get('requirement') or r.get('rule_description', '')}",
            "type": "Compliance" if item["reliable"] else "Data quality",
            "priority": _PRIORITY.get(item["quadrant"], "Normal"),
            "desc": f"{r.get('explanation', '')}\nAction: {item['action']}\nCitation: {item.get('citation')}\n"
                    f"Quadrant: {item['quadrant']}  Reasons: {'; '.join(item['risk_reasons']) or 'n/a'}",
        })
    for r in comp:  # FAILs that triage did not already queue (Q1 FAILs)
        if r.get("status") == "FAIL" and r.get("rule_id") not in seen:
            topics.append({"key": r["rule_id"], "title": f"[FAIL] {r.get('source_field')}: {r.get('required_value_description')}",
                           "type": "Compliance", "priority": "Major",
                           "desc": f"{r.get('explanation', '')}\nCitation: {r.get('citation')}"})
    return topics


def export_bcf(report: dict[str, Any], job_id: str, author: str = "buildcheck@advisory") -> bytes:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("bcf.version", '<?xml version="1.0" encoding="UTF-8"?>\n'
                   '<Version VersionId="2.1"><DetailedVersion>2.1</DetailedVersion></Version>')
        z.writestr("project.bcfp", '<?xml version="1.0" encoding="UTF-8"?>\n'
                   f'<ProjectExtension><Project ProjectId="{uuid.uuid5(uuid.NAMESPACE_URL, job_id)}">'
                   f'<Name>BUILDCheck {job_id}</Name></Project></ProjectExtension>')
        for t in build_topics(report):
            guid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{job_id}/{t['key']}"))
            z.writestr(f"{guid}/markup.bcf", _topic_xml(guid, t["title"], t["type"], "Open", t["priority"], t["desc"], author, now))
    return buf.getvalue()
