from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def now_ist_iso() -> str:
    """Return current Asia/Kolkata (+05:30) timestamp in ISO-8601 format."""
    return datetime.now(IST).isoformat(timespec="seconds")


@dataclass(slots=True)
class EmailRecord:
    id: int | None
    message_id: str
    sender: str
    subject: str
    thread_id: str | None = None
    recipient: str | None = None
    body_preview: str | None = None
    received_at: str | None = None
    category: str = "fyi"
    priority: str = "medium"
    summary: str | None = None
    needs_reply: bool = False
    is_read: bool = False
    processed_at: str = ""


@dataclass(slots=True)
class DraftRecord:
    id: int | None
    to_email: str
    subject: str
    body: str
    email_id: int | None = None
    message_id: str | None = None
    thread_id: str | None = None
    status: str = "PENDING"
    created_at: str = ""
    updated_at: str = ""
