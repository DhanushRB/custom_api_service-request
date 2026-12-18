"""Reference API for the Elgi Ultra Care voice bot.
Run (bash):       API_KEY=change-me uvicorn main:app --host 0.0.0.0 --port 8000
Run (PowerShell): $env:API_KEY="change-me"; uvicorn main:app --host 0.0.0.0 --port 8000
Set DATABASE_URL (PostgreSQL) in production so tickets persist across restarts;
falls back to local SQLite (DB_PATH) when DATABASE_URL is unset."""
from contextlib import closing
from datetime import datetime, timezone
import hmac
import json
import os
import sqlite3
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel

API_KEY = os.getenv("API_KEY", "change-me")
DB = os.getenv("DB_PATH", "ultracare.db")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
app = FastAPI(title="Ultra Care Service Requests")

CREATE_TABLE_SQL = """CREATE TABLE IF NOT EXISTS service_requests(
    ticket_id TEXT PRIMARY KEY, created_at TEXT, request_type TEXT, priority TEXT,
    customer_name TEXT, mobile_number TEXT, product_category TEXT, status TEXT, payload TEXT)"""


def _using_postgres() -> bool:
    return bool(DATABASE_URL)


def _ph() -> str:
    return "%s" if _using_postgres() else "?"


def _numeric_filter() -> str:
    if _using_postgres():
        return "ticket_id ~ '^[0-9]+$'"
    return "ticket_id <> '' AND ticket_id NOT GLOB '*[^0-9]*'"


def db():
    """Open a Postgres (if DATABASE_URL is set) or SQLite connection and ensure table exists."""
    if _using_postgres():
        import psycopg

        conn = psycopg.connect(DATABASE_URL)
        conn.execute(CREATE_TABLE_SQL)
        conn.commit()
        return conn
    conn = sqlite3.connect(DB)
    conn.execute(CREATE_TABLE_SQL)
    return conn


def require_api_key(x_api_key: str = Header(default="")) -> None:
    """Reject requests whose x-api-key header does not match API_KEY."""
    if not hmac.compare_digest(x_api_key, API_KEY):
        raise HTTPException(401, "Invalid API key")

class ServiceRequest(BaseModel):
    request_type: Literal["service_request", "agent_transfer", "callback"]
    priority: Literal["P1", "P2", "P3", "P4"]
    issue_summary: str
    customer_name: Optional[str] = ""
    mobile_number: Optional[str] = ""
    pincode: Optional[str] = ""
    full_address: Optional[str] = ""
    product_category: Optional[str] = "unknown"
    model_or_size: Optional[str] = ""
    serial_number: Optional[str] = ""
    purchase_month_year: Optional[str] = ""
    dealer_name: Optional[str] = ""
    bill_and_card_available: Optional[str] = "unknown"
    issue_code: Optional[str] = ""
    steps_tried: Optional[str] = ""
    safety_flag: Optional[bool] = False
    warranty_status_indicative: Optional[str] = "unknown"
    service_mode: Optional[str] = "not_decided"
    charges_quoted: Optional[str] = ""
    charge_consent: Optional[str] = "not_applicable"
    language: Optional[str] = "en"

def norm_ticket(t: str) -> str:
    """Normalize a spoken or typed ticket ID by stripping non-alphanumeric characters."""
    return "".join(ch for ch in t.upper() if ch.isalnum())


def norm_mobile(m: str) -> str:
    """Normalize a phone number to its trailing 10 digits when at least 10 digits exist."""
    digits = "".join(ch for ch in (m or "") if ch.isdigit())
    return digits[-10:] if len(digits) >= 10 else digits


def _fetch_status_row(tid: str):
    """Fetch status fields and mobile number for a normalized ticket_id."""
    p = _ph()
    with closing(db()) as conn:
        return conn.execute(
            f"SELECT status, created_at, priority, product_category, request_type, mobile_number "
            f"FROM service_requests WHERE ticket_id={p}",
            (tid,),
        ).fetchone()


def _format_full_request(ticket_id: str, status_val: str, created_at: str, payload_json: str) -> dict:
    """Merge DB columns with stored JSON payload for full ticket responses."""
    return {"ticket_id": ticket_id, "status": status_val, "created_at": created_at, **json.loads(payload_json)}


def _format_status_response(tid: str, row) -> dict:
    """Format a voice-safe status payload without customer PII."""
    return {
        "success": True,
        "found": True,
        "ticket_id": tid,
        "status": row[0],
        "status_message": STATUS_TEXT.get(row[0], "Your request is being processed."),
        "created_at": row[1],
        "priority": row[2],
        "product_category": row[3],
        "request_type": row[4],
    }


STATUS_TEXT = {
    "open": "Your request is registered and is waiting to be assigned to the Ultra Care team.",
    "in_progress": "Your request is being handled by the Ultra Care team.",
    "scheduled": "Your request has been scheduled by the Ultra Care team. They will contact you with the details.",
    "resolved": "Your request has been marked as resolved.",
    "closed": "Your request is closed.",
}


class StatusUpdate(BaseModel):
    status: Literal["open", "in_progress", "scheduled", "resolved", "closed"]


def save_request(req: ServiceRequest) -> str:
    """Persist a service request and return its next ascending numeric ticket_id."""
    pg = _using_postgres()
    p = _ph()
    with closing(db()) as conn:
        if pg:
            conn.execute("LOCK TABLE service_requests IN EXCLUSIVE MODE")
        else:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            f"SELECT COALESCE(MAX(CAST(ticket_id AS INTEGER)), 0) "
            f"FROM service_requests WHERE {_numeric_filter()}"
        ).fetchone()
        ticket_id = str(row[0] + 1)
        placeholders = ",".join([p] * 9)
        conn.execute(
            f"INSERT INTO service_requests VALUES ({placeholders})",
            (
                ticket_id,
                datetime.now(timezone.utc).isoformat(),
                req.request_type,
                req.priority,
                req.customer_name,
                req.mobile_number,
                req.product_category,
                "open",
                json.dumps(req.model_dump()),
            ),
        )
        conn.commit()
        return ticket_id


@app.post("/api/v1/service-requests", dependencies=[Depends(require_api_key)])
def create(req: ServiceRequest):
    ticket_id = save_request(req)
    return {"success": True, "ticket_id": ticket_id, "message": "Request stored"}


@app.get("/api/v1/service-requests", dependencies=[Depends(require_api_key)])
def list_requests(
    status: Optional[Literal["open", "in_progress", "scheduled", "resolved", "closed"]] = Query(default=None),
):
    """Return the full list of stored service requests in ascending ticket ID order."""
    p = _ph()
    order_clause = (
        f"ORDER BY CASE WHEN {_numeric_filter()} THEN CAST(ticket_id AS INTEGER) ELSE 0 END ASC, "
        f"created_at ASC"
    )
    with closing(db()) as conn:
        if status is not None:
            rows = conn.execute(
                f"SELECT ticket_id, status, created_at, payload FROM service_requests "
                f"WHERE status={p} {order_clause}",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT ticket_id, status, created_at, payload FROM service_requests {order_clause}"
            ).fetchall()
    items = [_format_full_request(r[0], r[1], r[2], r[3]) for r in rows]
    return {"success": True, "count": len(items), "service_requests": items}


@app.get("/api/v1/service-requests/status", dependencies=[Depends(require_api_key)])
def status_by_query(ticket_id: str = Query(...), mobile_number: str = Query(...)):
    """Voice-safe lookup verifying both ticket_id and registered mobile_number."""
    tid = norm_ticket(ticket_id)
    mid = norm_mobile(mobile_number)
    row = _fetch_status_row(tid) if tid and mid else None
    if not row or norm_mobile(row[5]) != mid:
        msg = "No matching service request was found for that ticket ID and mobile number."
        return {"success": False, "found": False, "status_message": msg, "message": msg}
    return _format_status_response(tid, row)


@app.get("/api/v1/service-requests/{ticket_id}/status", dependencies=[Depends(require_api_key)])
def status(ticket_id: str):
    """Voice-safe lookup: returns no name, mobile or address."""
    tid = norm_ticket(ticket_id)
    row = _fetch_status_row(tid)
    if not row:
        msg = "No request found with this number."
        return {"success": False, "found": False, "status_message": msg, "message": msg}
    return _format_status_response(tid, row)


@app.patch("/api/v1/service-requests/{ticket_id}/status", dependencies=[Depends(require_api_key)])
def update_status(ticket_id: str, body: StatusUpdate):
    """For the Ultra Care team / CRM to move a ticket forward."""
    tid = norm_ticket(ticket_id)
    p = _ph()
    with closing(db()) as conn:
        cur = conn.execute(f"UPDATE service_requests SET status={p} WHERE ticket_id={p}", (body.status, tid))
        conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(404, "Not found")
    return {"success": True, "ticket_id": tid, "status": body.status}


@app.get("/api/v1/service-requests/{ticket_id}", dependencies=[Depends(require_api_key)])
def get(ticket_id: str):
    tid = norm_ticket(ticket_id)
    p = _ph()
    with closing(db()) as conn:
        row = conn.execute(
            f"SELECT payload, status, created_at FROM service_requests WHERE ticket_id={p}",
            (tid,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Not found")
    return _format_full_request(tid, row[1], row[2], row[0])