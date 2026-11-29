"""SQLite persistence: runs (history), audit trail, approved-vendor master."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

JSON_COLS = ("submission", "findings", "stages", "decision", "comms", "diff")


def _path() -> str:
    return os.environ.get("VENDORGATE_DB") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "vendorgate.db"
    )


@contextmanager
def conn():
    c = sqlite3.connect(_path(), timeout=10)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_ref TEXT, created_at TEXT, vendor_name TEXT, country TEXT,
  status TEXT, final_status TEXT, risk_score INTEGER, risk_level TEXT,
  escalate INTEGER, duration_ms INTEGER, previous_run_id INTEGER, source TEXT,
  reviewed_by TEXT, review_note TEXT,
  submission TEXT, findings TEXT, stages TEXT, decision TEXT, comms TEXT, diff TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER, ts TEXT, actor TEXT, action TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS vendors (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  vendor_code TEXT, legal_name TEXT, country TEXT, tax_id TEXT, bank_key TEXT,
  case_ref TEXT, added_at TEXT
);
"""


def init_db(seed_vendors: list[dict] | None = None) -> None:
    with conn() as c:
        c.executescript(SCHEMA)
        n = c.execute("SELECT COUNT(*) FROM vendors").fetchone()[0]
        if n == 0 and seed_vendors:
            for v in seed_vendors:
                _insert_vendor(c, v)


def reset(seed_vendors: list[dict] | None = None) -> None:
    p = _path()
    if os.path.exists(p):
        os.remove(p)
    init_db(seed_vendors)


# ---- vendors --------------------------------------------------------------
def _insert_vendor(c, v: dict) -> str:
    n = c.execute("SELECT COUNT(*) FROM vendors").fetchone()[0] + 1
    code = v.get("vendor_code") or f"V{1000 + n}"
    c.execute(
        "INSERT INTO vendors (vendor_code, legal_name, country, tax_id, bank_key, case_ref, added_at) VALUES (?,?,?,?,?,?,?)",
        (code, v["legal_name"], v["country"], v["tax_id"], v["bank_key"], v.get("case_ref", ""), now()),
    )
    return code


def add_vendor(v: dict) -> str:
    with conn() as c:
        return _insert_vendor(c, v)


def vendors() -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM vendors ORDER BY id")]


# ---- runs -----------------------------------------------------------------
def next_case_ref() -> str:
    with conn() as c:
        n = c.execute("SELECT COUNT(DISTINCT case_ref) FROM runs").fetchone()[0] + 1
    return f"VND-{datetime.now().year}-{n:04d}"


def insert_run(r: dict) -> int:
    cols = [
        "case_ref", "created_at", "vendor_name", "country", "status", "final_status",
        "risk_score", "risk_level", "escalate", "duration_ms", "previous_run_id", "source",
    ] + list(JSON_COLS)
    vals = []
    for k in cols:
        v = r.get(k)
        if k in JSON_COLS:
            v = json.dumps(v, ensure_ascii=False, default=str)
        vals.append(v)
    with conn() as c:
        cur = c.execute(
            f"INSERT INTO runs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals
        )
        return cur.lastrowid


def _parse(row) -> dict:
    d = dict(row)
    for k in JSON_COLS:
        if d.get(k):
            d[k] = json.loads(d[k])
    return d


def get_run(run_id: int) -> dict | None:
    with conn() as c:
        row = c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return _parse(row) if row else None


def list_runs() -> list[dict]:
    with conn() as c:
        rows = c.execute("SELECT * FROM runs ORDER BY id DESC").fetchall()
    return [_parse(r) for r in rows]


def latest_run_for_case(case_ref: str) -> dict | None:
    with conn() as c:
        row = c.execute(
            "SELECT * FROM runs WHERE case_ref=? ORDER BY id DESC LIMIT 1", (case_ref,)
        ).fetchone()
    return _parse(row) if row else None


# ---- audit & human review ---------------------------------------------------
def audit(run_id: int, actor: str, action: str, detail: str = "") -> None:
    with conn() as c:
        c.execute(
            "INSERT INTO audit (run_id, ts, actor, action, detail) VALUES (?,?,?,?,?)",
            (run_id, now(), actor, action, detail),
        )


def audit_for(run_id: int) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM audit WHERE run_id=? ORDER BY id", (run_id,))]


def apply_review(run_id: int, reviewer: str, new_status: str, note: str) -> None:
    with conn() as c:
        c.execute(
            "UPDATE runs SET final_status=?, reviewed_by=?, review_note=? WHERE id=?",
            (new_status, reviewer, note, run_id),
        )
    audit(run_id, reviewer, f"human_review:{new_status}", note)
