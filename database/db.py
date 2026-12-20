from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from database.models import now_ist_iso

DATABASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = DATABASE_DIR.parent
DEFAULT_DB_PATH = DATABASE_DIR / "email_agent.db"
SCHEMA_PATH = DATABASE_DIR / "schema.sql"


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    env_path = (os.getenv("DATABASE_PATH") or "").strip()
    return Path(env_path) if env_path else DEFAULT_DB_PATH


def get_connection(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode and foreign keys."""
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(db_path: str | Path | None = None) -> None:
    """Initialize all SQLite tables from database/schema.sql."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with get_connection(db_path) as conn:
        conn.executescript(schema_sql)


def is_email_processed(message_id: str, db_path: str | Path | None = None) -> bool:
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM emails WHERE message_id = ? LIMIT 1",
            (message_id.strip(),),
        ).fetchone()
    return row is not None


def save_email(
    message_id: str,
    sender: str,
    subject: str,
    body_preview: str | None = None,
    thread_id: str | None = None,
    recipient: str | None = None,
    received_at: str | None = None,
    category: str = "fyi",
    priority: str = "medium",
    summary: str | None = None,
    needs_reply: bool = False,
    is_read: bool = False,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Insert or update a triaged email record."""
    init_db(db_path)
    now_str = now_ist_iso()
    clean_mid = message_id.strip()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO emails (
                message_id, thread_id, sender, recipient, subject, body_preview,
                received_at, category, priority, summary, needs_reply, is_read, processed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(message_id) DO UPDATE SET
                category = excluded.category,
                priority = excluded.priority,
                summary = COALESCE(excluded.summary, emails.summary),
                needs_reply = excluded.needs_reply,
                is_read = excluded.is_read,
                processed_at = excluded.processed_at
            """,
            (
                clean_mid,
                thread_id,
                sender.strip(),
                recipient,
                subject.strip(),
                body_preview,
                received_at,
                category.strip().lower(),
                priority.strip().lower(),
                summary,
                1 if needs_reply else 0,
                1 if is_read else 0,
                now_str,
            ),
        )
        row = conn.execute("SELECT * FROM emails WHERE message_id = ?", (clean_mid,)).fetchone()
    return dict(row) if row else {}


def list_emails(
    category: str | None = None,
    needs_reply: bool | None = None,
    limit: int = 25,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    init_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []
    if category:
        clauses.append("lower(category) = lower(?)")
        params.append(category.strip())
    if needs_reply is not None:
        clauses.append("needs_reply = ?")
        params.append(1 if needs_reply else 0)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM emails {where_sql} ORDER BY processed_at DESC, id DESC LIMIT ?",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_email_by_id(email_id: int, db_path: str | Path | None = None) -> dict[str, Any] | None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM emails WHERE id = ? LIMIT 1", (email_id,)).fetchone()
    return dict(row) if row else None


def create_draft(
    to_email: str,
    subject: str,
    body: str,
    email_id: int | None = None,
    message_id: str | None = None,
    thread_id: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create a pending reply draft in SQLite (never auto-sent)."""
    init_db(db_path)
    now_str = now_ist_iso()
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO drafts (
                email_id, message_id, thread_id, to_email, subject, body, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
            """,
            (email_id, message_id, thread_id, to_email.strip(), subject.strip(), body, now_str, now_str),
        )
        row = conn.execute("SELECT * FROM drafts WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row) if row else {}


def list_drafts(
    status: str | None = "PENDING",
    limit: int = 25,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    init_db(db_path)
    with get_connection(db_path) as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM drafts WHERE upper(status) = upper(?) ORDER BY id DESC LIMIT ?",
                (status.strip(), limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM drafts ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [dict(r) for r in rows]


def get_draft(draft_id: int, db_path: str | Path | None = None) -> dict[str, Any] | None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM drafts WHERE id = ? LIMIT 1", (draft_id,)).fetchone()
    return dict(row) if row else None


def update_draft(
    draft_id: int,
    subject: str | None = None,
    body: str | None = None,
    to_email: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Update to_email/subject/body of an existing pending draft before sending."""
    init_db(db_path)
    now_str = now_ist_iso()
    with get_connection(db_path) as conn:
        current = conn.execute("SELECT * FROM drafts WHERE id = ? LIMIT 1", (draft_id,)).fetchone()
        if not current:
            return None
        new_to = to_email.strip() if to_email is not None else current["to_email"]
        new_subject = subject.strip() if subject is not None else current["subject"]
        new_body = body if body is not None else current["body"]
        conn.execute(
            "UPDATE drafts SET to_email = ?, subject = ?, body = ?, updated_at = ? WHERE id = ?",
            (new_to, new_subject, new_body, now_str, draft_id),
        )
        row = conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    return dict(row) if row else None


def update_draft_status(
    draft_id: int,
    status: str,
    body: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    init_db(db_path)
    now_str = now_ist_iso()
    with get_connection(db_path) as conn:
        if body is not None:
            conn.execute(
                "UPDATE drafts SET status = ?, body = ?, updated_at = ? WHERE id = ?",
                (status.upper(), body, now_str, draft_id),
            )
        else:
            conn.execute(
                "UPDATE drafts SET status = ?, updated_at = ? WHERE id = ?",
                (status.upper(), now_str, draft_id),
            )
        row = conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    return dict(row) if row else None


def log_action(
    action: str,
    detail: str | None = None,
    email_id: int | None = None,
    db_path: str | Path | None = None,
) -> None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            "INSERT INTO action_logs (email_id, action, detail, created_at) VALUES (?, ?, ?, ?)",
            (email_id, action, detail, now_ist_iso()),
        )


def get_stats(db_path: str | Path | None = None) -> dict[str, int]:
    init_db(db_path)
    with get_connection(db_path) as conn:
        total_emails = conn.execute("SELECT COUNT(*) FROM emails").fetchone()[0]
        needs_reply = conn.execute("SELECT COUNT(*) FROM emails WHERE needs_reply = 1").fetchone()[0]
        pending_drafts = conn.execute(
            "SELECT COUNT(*) FROM drafts WHERE status = 'PENDING'"
        ).fetchone()[0]
        sent_drafts = conn.execute("SELECT COUNT(*) FROM drafts WHERE status = 'SENT'").fetchone()[0]
    return {
        "total_emails": int(total_emails),
        "needs_reply": int(needs_reply),
        "pending_drafts": int(pending_drafts),
        "sent_drafts": int(sent_drafts),
    }
