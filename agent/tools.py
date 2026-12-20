from __future__ import annotations

import base64
import email
import imaplib
import io
import json
import mimetypes
import os
import smtplib
import sys
from email.header import decode_header
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from dotenv import dotenv_values

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from database import (  # noqa: E402
    DEFAULT_DB_PATH,
    create_draft,
    get_draft,
    get_email_by_id,
    get_stats,
    init_db,
    is_email_processed,
    list_drafts,
    list_emails,
    log_action,
    save_email,
    update_draft_status,
)
from rag import search_skills_rag  # noqa: E402


def load_env_config() -> dict[str, str]:
    """Load .env from project root and normalize key variants."""
    env_path = ROOT_DIR / ".env"
    if env_path.exists():
        normalized_lines: list[str] = []
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = raw_line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                k, v = stripped.split("=", 1)
                norm_k = k.strip().upper().replace(" ", "_")
                if norm_k == "GROQ_API":
                    norm_k = "GROQ_API_KEY"
                normalized_lines.append(f"{norm_k}={v.strip()}")
            else:
                normalized_lines.append(raw_line)

        parsed = dotenv_values(stream=io.StringIO("\n".join(normalized_lines)))
        for k, v in parsed.items():
            if k and v is not None:
                os.environ.setdefault(k, v.strip())

    return {
        "groq_api_key": (os.getenv("GROQ_API_KEY") or "").strip(),
        "groq_model": (os.getenv("GROQ_MODEL") or "openai/gpt-oss-120b").strip(),
        "email_address": (os.getenv("EMAIL_ADDRESS") or "").strip(),
        "email_app_password": (os.getenv("EMAIL_APP_PASSWORD") or "").strip(),
        "imap_host": (os.getenv("IMAP_HOST") or "imap.gmail.com").strip(),
        "imap_port": (os.getenv("IMAP_PORT") or "993").strip(),
        "smtp_host": (os.getenv("SMTP_HOST") or "smtp.gmail.com").strip(),
        "smtp_port": (os.getenv("SMTP_PORT") or "465").strip(),
        "db_path": (os.getenv("DATABASE_PATH") or str(DEFAULT_DB_PATH)).strip(),
    }


def _decode_mime_header(raw_value: str | None) -> str:
    if not raw_value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw_value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _extract_body_text(msg: email.message.Message, max_chars: int = 4000) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            disp = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        text = "\n\n".join(plain_parts)
    elif html_parts:
        soup = BeautifulSoup("\n".join(html_parts), "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        text = " ".join(soup.get_text(" ", strip=True).split())
    else:
        text = ""

    return text.strip()[:max_chars]


def fetch_unread_emails(limit: int = 10) -> dict[str, Any]:
    """Fetch unread emails from IMAP inbox using BODY.PEEK[] (non-destructive)."""
    cfg = load_env_config()
    addr = cfg["email_address"]
    pwd = cfg["email_app_password"]
    if not addr or not pwd:
        return {
            "configured": False,
            "count": 0,
            "emails": [],
            "error": (
                "Email credentials not configured. Add EMAIL_ADDRESS and EMAIL_APP_PASSWORD "
                "to your .env file (for Gmail, generate an App Password)."
            ),
        }

    emails: list[dict[str, Any]] = []
    mail = imaplib.IMAP4_SSL(cfg["imap_host"], int(cfg["imap_port"]))
    try:
        mail.login(addr, pwd)
        mail.select("INBOX")
        status, data = mail.search(None, "UNSEEN")
        if status != "OK" or not data or not data[0]:
            return {"configured": True, "count": 0, "emails": []}

        msg_nums = data[0].split()[-limit:]
        for num in reversed(msg_nums):
            res, msg_data = mail.fetch(num, "(BODY.PEEK[])")
            if res != "OK" or not msg_data:
                continue
            raw_bytes = None
            for part in msg_data:
                if isinstance(part, tuple):
                    raw_bytes = part[1]
                    break
            if not raw_bytes:
                continue

            parsed = email.message_from_bytes(raw_bytes)
            msg_id = (_decode_mime_header(parsed.get("Message-ID")) or f"imap-{num.decode()}").strip()
            sender = _decode_mime_header(parsed.get("From"))
            recipient = _decode_mime_header(parsed.get("To"))
            subject = _decode_mime_header(parsed.get("Subject")) or "(No Subject)"
            date_hdr = _decode_mime_header(parsed.get("Date"))
            body = _extract_body_text(parsed)

            emails.append(
                {
                    "message_id": msg_id,
                    "thread_id": _decode_mime_header(parsed.get("In-Reply-To")) or msg_id,
                    "sender": sender,
                    "recipient": recipient,
                    "subject": subject,
                    "received_at": date_hdr,
                    "body": body,
                }
            )
    finally:
        try:
            mail.logout()
        except Exception:
            pass

    return {"configured": True, "count": len(emails), "emails": emails}


def send_email_via_smtp(
    to_email: str,
    subject: str,
    body: str,
    in_reply_to: str | None = None,
    cc: str | None = None,
    bcc: str | None = None,
    html_body: str | None = None,
    attachments: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Send an email via SMTP SSL (called only after explicit user send/approval)."""
    cfg = load_env_config()
    addr = cfg["email_address"]
    pwd = cfg["email_app_password"]
    if not addr or not pwd:
        raise RuntimeError(
            "Cannot send email: set EMAIL_ADDRESS and EMAIL_APP_PASSWORD in .env."
        )

    def _clean_list(raw: str | None) -> list[str]:
        if not raw:
            return []
        out: list[str] = []
        for part in raw.split(","):
            _, parsed = parseaddr(part.strip())
            if parsed:
                out.append(parsed)
        return out

    to_list = _clean_list(to_email)
    if not to_list:
        raise RuntimeError("Recipient 'To' email address is required.")
    cc_list = _clean_list(cc)
    bcc_list = _clean_list(bcc)

    msg = EmailMessage()
    msg["From"] = addr
    msg["To"] = ", ".join(to_list)
    if cc_list:
        msg["Cc"] = ", ".join(cc_list)
    msg["Subject"] = subject.strip()
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to

    plain_text = body.strip()
    if html_body:
        if not plain_text:
            plain_text = BeautifulSoup(html_body, "html.parser").get_text("\n", strip=True)
        msg.set_content(plain_text)
        msg.add_alternative(html_body, subtype="html")
    else:
        msg.set_content(plain_text)

    if attachments:
        for att in attachments:
            filename = (att.get("filename") or "attachment").strip()
            raw_b64 = att.get("data_b64") or ""
            if not raw_b64:
                continue
            raw_bytes = base64.b64decode(raw_b64)
            ctype = att.get("content_type") or mimetypes.guess_type(filename)[0] or "application/octet-stream"
            if "/" in ctype:
                maintype, subtype = ctype.split("/", 1)
            else:
                maintype, subtype = "application", "octet-stream"
            msg.add_attachment(raw_bytes, maintype=maintype, subtype=subtype, filename=filename)

    all_recipients = to_list + cc_list + bcc_list
    with smtplib.SMTP_SSL(cfg["smtp_host"], int(cfg["smtp_port"]), timeout=30) as smtp:
        smtp.login(addr, pwd)
        smtp.send_message(msg, to_addrs=all_recipients)

    return {"sent": True, "to": ", ".join(to_list), "subject": subject}


def send_approved_draft(draft_id: int) -> dict[str, Any]:
    """Send a pending draft from SQLite via SMTP and mark it SENT."""
    draft = get_draft(draft_id)
    if not draft:
        return {"error": f"Draft #{draft_id} not found"}
    if draft["status"] != "PENDING":
        return {"error": f"Draft #{draft_id} is already {draft['status']}"}

    result = send_email_via_smtp(
        to_email=draft["to_email"],
        subject=draft["subject"],
        body=draft["body"],
        in_reply_to=draft.get("message_id"),
    )
    updated = update_draft_status(draft_id, "SENT")
    log_action("SEND_DRAFT", f"Sent draft #{draft_id} to {draft['to_email']}", draft.get("email_id"))
    return {"status": "SENT", "draft": updated, "smtp": result}


def discard_draft(draft_id: int) -> dict[str, Any]:
    """Mark a pending draft as DISCARDED."""
    draft = get_draft(draft_id)
    if not draft:
        return {"error": f"Draft #{draft_id} not found"}
    updated = update_draft_status(draft_id, "DISCARDED")
    log_action("DISCARD_DRAFT", f"Discarded draft #{draft_id}", draft.get("email_id"))
    return {"status": "DISCARDED", "draft": updated}


def extract_document_text(filename: str, raw_bytes: bytes, max_chars: int = 16000) -> str:
    """Extract clean readable text from uploaded .pdf, .docx, .txt, .md, .csv, or .json files."""
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = [p.extract_text() or "" for p in reader.pages]
        text = "\n\n".join(pages)
    elif ext == ".docx":
        import docx

        document = docx.Document(io.BytesIO(raw_bytes))
        text = "\n".join(p.text for p in document.paragraphs if p.text.strip())
    elif ext in {".txt", ".md", ".csv", ".json", ".log", ".html"}:
        text = raw_bytes.decode("utf-8", errors="replace")
    else:
        raise ValueError(
            f"Unsupported document type '{ext}'. Supported: .pdf, .docx, .txt, .md, .csv, .json"
        )

    cleaned = text.strip()
    if not cleaned:
        raise ValueError(f"No readable text found inside '{filename}'.")
    return cleaned[:max_chars]


# Groq / OpenAI-compatible function-calling schemas
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "fetch_unread_emails",
            "description": "Fetch unread emails from the user's IMAP inbox without marking them read.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Max unread emails to fetch (default 10)"}
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_emails",
            "description": "List triaged emails saved in the local SQLite database.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "description": "Filter by category: urgent, action_required, meeting, fyi, newsletter, spam",
                    },
                    "needs_reply": {"type": "boolean", "description": "Filter emails needing a reply"},
                    "limit": {"type": "integer", "description": "Max rows to return (default 20)"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_email_triage",
            "description": "Save or update a triaged email in SQLite.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message_id": {"type": "string"},
                    "sender": {"type": "string"},
                    "subject": {"type": "string"},
                    "body_preview": {"type": "string"},
                    "category": {"type": "string"},
                    "priority": {"type": "string", "description": "high, medium, or low"},
                    "summary": {"type": "string"},
                    "needs_reply": {"type": "boolean"},
                },
                "required": ["message_id", "sender", "subject", "category", "priority", "summary", "needs_reply"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_reply_draft",
            "description": "Create a PENDING email reply draft in SQLite. Never auto-sends.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to_email": {"type": "string"},
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                    "email_id": {"type": "integer", "description": "Optional linked email ID in SQLite"},
                },
                "required": ["to_email", "subject", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_drafts",
            "description": "List email reply drafts in SQLite (default status: PENDING).",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "description": "PENDING, SENT, or DISCARDED"}
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_approved_draft",
            "description": "Send a PENDING draft via SMTP ONLY when the user explicitly asks to send it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "draft_id": {"type": "integer"}
                },
                "required": ["draft_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "discard_draft",
            "description": "Discard a pending reply draft by ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "draft_id": {"type": "integer"}
                },
                "required": ["draft_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_inbox_stats",
            "description": "Get counts of tracked emails, emails needing reply, pending drafts, and sent drafts.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_skills_rag",
            "description": (
                "Search the local ChromaDB RAG knowledge base of loaded skills "
                "(`emails` for marketing & sequence copywriting, `humanizer-zh` for natural humanizing/de-AI editing, "
                "`recipe-draft-email-from-doc` for drafting emails from documents)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What guidance or template to retrieve"},
                    "skill_name": {
                        "type": "string",
                        "description": "Optional skill filter: emails, humanizer-zh, or recipe-draft-email-from-doc",
                    },
                    "top_k": {"type": "integer", "description": "Number of chunks to retrieve (default 4)"},
                },
                "required": ["query"],
            },
        },
    },
]


def execute_tool(name: str, arguments_json: str) -> str:
    """Dispatch a Groq tool call and return JSON string output."""
    try:
        args = json.loads(arguments_json) if arguments_json else {}
    except json.JSONDecodeError as exc:
        return json.dumps({"error": f"Invalid tool arguments JSON: {exc}"})

    dispatch = {
        "fetch_unread_emails": lambda a: fetch_unread_emails(limit=int(a.get("limit", 10))),
        "list_emails": lambda a: list_emails(
            category=a.get("category"),
            needs_reply=a.get("needs_reply"),
            limit=int(a.get("limit", 20)),
        ),
        "save_email_triage": lambda a: save_email(
            message_id=a["message_id"],
            sender=a["sender"],
            subject=a["subject"],
            body_preview=a.get("body_preview"),
            category=a["category"],
            priority=a["priority"],
            summary=a.get("summary"),
            needs_reply=bool(a.get("needs_reply", False)),
        ),
        "create_reply_draft": lambda a: create_draft(
            to_email=a["to_email"],
            subject=a["subject"],
            body=a["body"],
            email_id=a.get("email_id"),
        ),
        "list_drafts": lambda a: list_drafts(status=a.get("status", "PENDING")),
        "send_approved_draft": lambda a: send_approved_draft(draft_id=int(a["draft_id"])),
        "discard_draft": lambda a: discard_draft(draft_id=int(a["draft_id"])),
        "get_inbox_stats": lambda _a: get_stats(),
        "search_skills_rag": lambda a: {
            "results": search_skills_rag(
                query=a["query"],
                skill_name=a.get("skill_name"),
                top_k=int(a.get("top_k", 4)),
            )
        },
    }

    handler = dispatch.get(name)
    if not handler:
        return json.dumps({"error": f"Unknown tool: {name}"})

    try:
        result = handler(args)
        return json.dumps(result, default=str)
    except Exception as exc:
        return json.dumps({"error": str(exc)})
