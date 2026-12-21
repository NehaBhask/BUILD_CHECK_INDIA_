"""SQLite access for the MIS register and the site-twin state history (one file, own tables)."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from backend.config import get_settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS submissions (
    job_id TEXT PRIMARY KEY,
    twin_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    municipality TEXT,
    source_format TEXT,
    source_ref TEXT,              -- sha256 prefix of the file name; names can carry owner identifiers
    extraction_mode TEXT,
    ruleset_version TEXT,
    first_overall_status TEXT,
    overall_status TEXT,
    revisions INTEGER NOT NULL DEFAULT 0,
    checked_rules INTEGER,
    duration_s REAL
);
CREATE TABLE IF NOT EXISTS rule_outcomes (
    job_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    field TEXT,
    status TEXT NOT NULL,
    quadrant TEXT,
    near_threshold INTEGER,
    citation TEXT,
    PRIMARY KEY (job_id, rule_id)
);
CREATE TABLE IF NOT EXISTS field_confidence (
    job_id TEXT NOT NULL,
    field TEXT NOT NULL,
    level TEXT NOT NULL,
    PRIMARY KEY (job_id, field)
);
CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    job_id TEXT,
    twin_id TEXT,
    event TEXT NOT NULL,
    actor TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS twin_states (
    twin_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    ts TEXT NOT NULL,
    trigger TEXT NOT NULL,        -- extraction | reviewer_edit | resubmission
    actor TEXT,
    note TEXT,
    job_id TEXT,
    content_hash TEXT NOT NULL,
    overall_status TEXT,
    rule_status TEXT,             -- JSON {rule_id: status}, applicable rules only
    triage_counts TEXT,           -- JSON
    municipality TEXT,
    plan_json TEXT NOT NULL,
    PRIMARY KEY (twin_id, version)
);
CREATE INDEX IF NOT EXISTS ix_audit_job ON audit_events(job_id);
CREATE INDEX IF NOT EXISTS ix_twin_job ON twin_states(job_id);
"""


def default_path() -> Path:
    return Path(get_settings().mis_db_path)


@contextmanager
def connect(path: Optional[str | Path] = None) -> Iterator[sqlite3.Connection]:
    p = Path(path) if path else default_path()
    if str(p) != ":memory:":
        p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
