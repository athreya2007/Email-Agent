from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

AGENT_DIR = Path(__file__).resolve().parent
ROOT_DIR = AGENT_DIR.parent
for p in (str(ROOT_DIR), str(AGENT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from agent import EmailAgent  # noqa: E402
from database import (  # noqa: E402
    create_draft,
    get_draft,
    get_stats,
    init_db,
    list_drafts,
    list_emails,
    log_action,
    update_draft,
    update_draft_status,
)
from tools import discard_draft, load_env_config, send_approved_draft, send_email_via_smtp  # noqa: E402

DEMO_EMAILS: list[dict[str, Any]] = [
    {
        "message_id": "<demo-urgent-001@example.com>",
        "thread_id": "<demo-urgent-001@example.com>",
        "sender": "Priya Nair <priya.nair@acme.io>",
        "recipient": "me@example.com",
        "subject": "Quick confirmation needed: Q1 API Rollout Call tomorrow 11 AM",
        "received_at": "2026-12-20 18:10 +05:30",
        "body": (
            "Hi! Can you confirm if tomorrow at 11:00 AM IST works for our Q1 API rollout sync? "
            "Also let me know if we should include Rohan from DevOps."
        ),
    },
    {
        "message_id": "<demo-fyi-002@example.com>",
        "thread_id": "<demo-fyi-002@example.com>",
        "sender": "Cloud Billing <billing@cloudprovider.com>",
        "recipient": "me@example.com",
        "subject": "Your December invoice #INV-8821 is ready",
        "received_at": "2026-12-20 16:40 +05:30",
        "body": "Hello, your monthly invoice for $18.40 has been paid automatically. No action is required.",
    },
    {
        "message_id": "<demo-action-003@example.com>",
        "thread_id": "<demo-action-003@example.com>",
        "sender": "Alex Rivera <alex@clientcorp.com>",
        "recipient": "me@example.com",
        "subject": "Proposal feedback & revised timeline?",
        "received_at": "2026-12-20 14:15 +05:30",
        "body": (
            "Thanks for sending the draft proposal. Our leadership team wants to move the kick-off "
            "to Jan 6. Could you send over an updated milestone schedule by Tuesday?"
        ),
    },
]

load_env_config()
init_db()

app = FastAPI(title="Auto Email Agent API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1)
    history: list[ChatMessage] = Field(default_factory=list)


class PollRequest(BaseModel):
    limit: int = Field(default=10, ge=1, le=50)
    demo: bool = False


class DraftPatchRequest(BaseModel):
    subject: str | None = None
    body: str | None = None


class GenerateRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    tone: str = "Direct"


class HumanizeRequest(BaseModel):
    subject: str = ""
    html_body: str = Field(..., min_length=1)
    draft_id: int | None = None


class SendComposedRequest(BaseModel):
    to_email: str = Field(..., min_length=1)
    cc: str | None = None
    bcc: str | None = None
    subject: str = ""
    html_body: str = ""
    plain_body: str = ""
    draft_id: int | None = None


@app.get("/api/health")
def health() -> dict[str, Any]:
    cfg = load_env_config()
    return {
        "status": "ok",
        "model": cfg["groq_model"],
        "groq_configured": bool(cfg["groq_api_key"]),
        "email_configured": bool(cfg["email_address"] and cfg["email_app_password"]),
    }


@app.get("/api/stats")
def stats() -> dict[str, int]:
    return get_stats()


@app.get("/api/emails")
def get_emails(
    category: str | None = None,
    needs_reply: bool | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    rows = list_emails(category=category or None, needs_reply=needs_reply, limit=limit)
    return {"emails": rows}


@app.get("/api/drafts")
def get_drafts(status: str = "PENDING", limit: int = 50) -> dict[str, Any]:
    rows = list_drafts(status=status or None, limit=limit)
    return {"drafts": rows}


@app.patch("/api/drafts/{draft_id}")
def edit_draft(draft_id: int, req: DraftPatchRequest) -> dict[str, Any]:
    existing = get_draft(draft_id)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Draft #{draft_id} not found")
    if existing["status"] != "PENDING":
        raise HTTPException(status_code=409, detail=f"Draft #{draft_id} is {existing['status']}")
    updated = update_draft(draft_id, subject=req.subject, body=req.body)
    return {"draft": updated}


@app.post("/api/drafts/{draft_id}/send")
def send_draft(draft_id: int) -> dict[str, Any]:
    try:
        res = send_approved_draft(draft_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return res


@app.post("/api/drafts/{draft_id}/discard")
def remove_draft(draft_id: int) -> dict[str, Any]:
    res = discard_draft(draft_id)
    if "error" in res:
        raise HTTPException(status_code=404, detail=res["error"])
    return res


@app.post("/api/poll")
def poll_inbox(req: PollRequest) -> dict[str, Any]:
    try:
        bot = EmailAgent()
        override = DEMO_EMAILS if req.demo else None
        report = bot.process_inbox(limit=req.limit, emails_override=override)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if report.get("error"):
        raise HTTPException(status_code=400, detail=report["error"])
    return report


@app.post("/api/generate")
def generate_email_endpoint(req: GenerateRequest) -> dict[str, Any]:
    try:
        bot = EmailAgent()
        generated = bot.generate_email(req.prompt, tone=req.tone)
        to_email = generated.get("to_email") or ""
        subject = generated.get("subject") or "Draft Email"
        html_body = generated.get("html_body") or ""
        saved = create_draft(
            to_email=to_email or "recipient@example.com",
            subject=subject,
            body=html_body,
        )
        log_action("GENERATE_EMAIL", f"Draft #{saved.get('id')} ({req.tone})")
        return {
            "draft_id": saved.get("id"),
            "to_email": to_email,
            "subject": subject,
            "html_body": html_body,
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/humanize")
def humanize_email_endpoint(req: HumanizeRequest) -> dict[str, Any]:
    try:
        bot = EmailAgent()
        rewritten = bot.humanize_email(req.subject, req.html_body)
        subject = rewritten.get("subject") or req.subject
        html_body = rewritten.get("html_body") or req.html_body
        if req.draft_id:
            update_draft(req.draft_id, subject=subject, body=html_body)
        return {"subject": subject, "html_body": html_body}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/send")
def send_composed_endpoint(req: SendComposedRequest) -> dict[str, Any]:
    try:
        smtp_res = send_email_via_smtp(
            to_email=req.to_email,
            subject=req.subject or "(No Subject)",
            body=req.plain_body,
            cc=req.cc,
            bcc=req.bcc,
            html_body=req.html_body or None,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    saved_body = req.html_body or req.plain_body
    if req.draft_id and get_draft(req.draft_id):
        update_draft(req.draft_id, subject=req.subject, body=saved_body)
        draft = update_draft_status(req.draft_id, "SENT")
    else:
        created = create_draft(
            to_email=req.to_email,
            subject=req.subject or "(No Subject)",
            body=saved_body,
        )
        draft = update_draft_status(created["id"], "SENT")

    log_action("SEND_EMAIL", f"Sent to {req.to_email}")
    return {"status": "SENT", "smtp": smtp_res, "draft": draft}


@app.post("/api/chat")
def chat_with_agent(req: ChatRequest) -> dict[str, Any]:
    try:
        bot = EmailAgent()
        hist = [{"role": m.role, "content": m.content} for m in req.history]
        reply = bot.run(req.message, history=hist)
        return {"reply": reply, "stats": get_stats()}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# Serve production React build when `frontend/dist` exists
DIST_DIR = ROOT_DIR / "frontend" / "dist"
if DIST_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(DIST_DIR), html=True), name="frontend")
