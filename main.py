from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel, EmailStr
from typing import Optional, List
import sqlite3
import uuid
import os
from datetime import datetime

app = FastAPI(title="Support CRM API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

DB_PATH = os.path.join(os.path.dirname(__file__), "crm.db")
FRONTEND_PATH = os.path.join(os.path.dirname(__file__), "..", "frontend")


# ── Database setup ──────────────────────────────────────────────────────────

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.executescript("""
        CREATE TABLE IF NOT EXISTS tickets (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_id     TEXT    UNIQUE NOT NULL,
            customer_name TEXT    NOT NULL,
            customer_email TEXT   NOT NULL,
            subject       TEXT    NOT NULL,
            description   TEXT    NOT NULL,
            status        TEXT    NOT NULL DEFAULT 'Open',
            priority      TEXT    NOT NULL DEFAULT 'Medium',
            created_at    TEXT    NOT NULL,
            updated_at    TEXT    NOT NULL
        );

        CREATE TABLE IF NOT EXISTS notes (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_id  TEXT NOT NULL REFERENCES tickets(ticket_id),
            note_text  TEXT NOT NULL,
            author     TEXT NOT NULL DEFAULT 'Agent',
            created_at TEXT NOT NULL
        );
    """)
    conn.commit()
    conn.close()


init_db()


# ── Helpers ──────────────────────────────────────────────────────────────────

def generate_ticket_id():
    conn = get_db()
    row = conn.execute("SELECT COUNT(*) as cnt FROM tickets").fetchone()
    num = row["cnt"] + 1
    conn.close()
    return f"TKT-{num:04d}"


def now_iso():
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


# ── Pydantic models ───────────────────────────────────────────────────────────

class CreateTicketRequest(BaseModel):
    customer_name: str
    customer_email: str
    subject: str
    description: str
    priority: Optional[str] = "Medium"


class UpdateTicketRequest(BaseModel):
    status: Optional[str] = None
    note: Optional[str] = None
    author: Optional[str] = "Agent"
    priority: Optional[str] = None


# ── API Routes ────────────────────────────────────────────────────────────────

@app.post("/api/tickets", status_code=201)
def create_ticket(body: CreateTicketRequest):
    ticket_id = generate_ticket_id()
    ts = now_iso()
    conn = get_db()
    try:
        conn.execute(
            """INSERT INTO tickets
               (ticket_id, customer_name, customer_email, subject, description,
                status, priority, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (ticket_id, body.customer_name, body.customer_email,
             body.subject, body.description, "Open",
             body.priority or "Medium", ts, ts)
        )
        conn.commit()
    finally:
        conn.close()
    return {"ticket_id": ticket_id, "created_at": ts}


@app.get("/api/tickets")
def list_tickets(
    status: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
):
    conn = get_db()
    sql = "SELECT ticket_id, customer_name, customer_email, subject, status, priority, created_at FROM tickets WHERE 1=1"
    params = []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if priority:
        sql += " AND priority = ?"
        params.append(priority)
    if search:
        sql += " AND (customer_name LIKE ? OR customer_email LIKE ? OR ticket_id LIKE ? OR subject LIKE ? OR description LIKE ?)"
        s = f"%{search}%"
        params.extend([s, s, s, s, s])
    sql += " ORDER BY created_at DESC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/api/tickets/{ticket_id}")
def get_ticket(ticket_id: str):
    conn = get_db()
    ticket = conn.execute("SELECT * FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone()
    if not ticket:
        conn.close()
        raise HTTPException(status_code=404, detail="Ticket not found")
    notes = conn.execute(
        "SELECT * FROM notes WHERE ticket_id = ? ORDER BY created_at ASC", (ticket_id,)
    ).fetchall()
    conn.close()
    return {**dict(ticket), "notes": [dict(n) for n in notes]}


@app.put("/api/tickets/{ticket_id}")
def update_ticket(ticket_id: str, body: UpdateTicketRequest):
    conn = get_db()
    ticket = conn.execute("SELECT id FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone()
    if not ticket:
        conn.close()
        raise HTTPException(status_code=404, detail="Ticket not found")
    ts = now_iso()
    if body.status or body.priority:
        fields, vals = [], []
        if body.status:
            fields.append("status = ?"); vals.append(body.status)
        if body.priority:
            fields.append("priority = ?"); vals.append(body.priority)
        fields.append("updated_at = ?"); vals.append(ts)
        vals.append(ticket_id)
        conn.execute(f"UPDATE tickets SET {', '.join(fields)} WHERE ticket_id = ?", vals)
    if body.note and body.note.strip():
        conn.execute(
            "INSERT INTO notes (ticket_id, note_text, author, created_at) VALUES (?,?,?,?)",
            (ticket_id, body.note.strip(), body.author or "Agent", ts)
        )
    conn.commit()
    conn.close()
    return {"success": True, "updated_at": ts}


@app.delete("/api/tickets/{ticket_id}")
def delete_ticket(ticket_id: str):
    conn = get_db()
    ticket = conn.execute("SELECT id FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone()
    if not ticket:
        conn.close()
        raise HTTPException(status_code=404, detail="Ticket not found")
    conn.execute("DELETE FROM notes WHERE ticket_id = ?", (ticket_id,))
    conn.execute("DELETE FROM tickets WHERE ticket_id = ?", (ticket_id,))
    conn.commit()
    conn.close()
    return {"success": True}


@app.get("/api/stats")
def get_stats():
    conn = get_db()
    total = conn.execute("SELECT COUNT(*) as c FROM tickets").fetchone()["c"]
    open_c = conn.execute("SELECT COUNT(*) as c FROM tickets WHERE status='Open'").fetchone()["c"]
    inprog = conn.execute("SELECT COUNT(*) as c FROM tickets WHERE status='In Progress'").fetchone()["c"]
    closed = conn.execute("SELECT COUNT(*) as c FROM tickets WHERE status='Closed'").fetchone()["c"]
    conn.close()
    return {"total": total, "open": open_c, "in_progress": inprog, "closed": closed}


# ── Serve frontend ────────────────────────────────────────────────────────────

app.mount("/static", StaticFiles(directory=os.path.join(FRONTEND_PATH, "static")), name="static")


@app.get("/{full_path:path}")
def serve_frontend(full_path: str):
    return FileResponse(os.path.join(FRONTEND_PATH, "templates", "index.html"))
