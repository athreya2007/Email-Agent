from __future__ import annotations

import os
import sys
import threading
from contextlib import asynccontextmanager
from email.utils import parseaddr
from pathlib import Path
from typing import Any

import requests
from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

AGENT_DIR = Path(__file__).resolve().parent
ROOT_DIR = AGENT_DIR.parent
for p in (str(ROOT_DIR), str(AGENT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from agent import EmailAgent, InvalidPromptError  # noqa: E402
from auth import (  # noqa: E402
    get_better_auth_internal_url,
    get_gmail_sender_record,
    get_google_redirect_uri,
    is_google_oauth_configured,
    require_current_user,
)
from database import (  # noqa: E402
    create_draft,
    get_draft,
    get_stats,
    init_db,
    is_postgres_backend,
    list_drafts,
    list_emails,
    log_action,
    update_draft,
    update_draft_status,
)
from rag import ensure_skills_indexed, search_skills_rag  # noqa: E402
from tools import (  # noqa: E402
    discard_draft,
    extract_attachment_context,
    get_email_template,
    list_email_templates,
    load_env_config,
    send_approved_draft,
    send_email_for_user,
)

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
SKILLS_INDEX_INFO: dict[str, Any] = {"indexed": False, "warming": True}


def _warmup_services() -> None:
    global SKILLS_INDEX_INFO
    try:
        init_db()
    except Exception:
        pass
    try:
        SKILLS_INDEX_INFO = ensure_skills_indexed()
    except Exception:
        pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    threading.Thread(target=_warmup_services, daemon=True).start()
    yield


app = FastAPI(title="Auto Email Agent API", version="1.0.0", lifespan=lifespan)

_extra_cors = [o.strip() for o in (os.getenv("CORS_ORIGINS") or "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
        *_extra_cors,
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


class DraftCreateRequest(BaseModel):
    to_email: str = ""
    subject: str = ""
    body: str = ""


class DraftPatchRequest(BaseModel):
    to_email: str | None = None
    subject: str | None = None
    body: str | None = None


class GenerateRequest(BaseModel):
    prompt: str = ""
    tone: str = "Direct"
    mode: str = "standard"
    doc_text: str | None = None
    doc_name: str | None = None


class HumanizeRequest(BaseModel):
    subject: str = ""
    html_body: str = Field(..., min_length=1)
    draft_id: int | None = None


class EditDraftRequest(BaseModel):
    instruction: str = ""
    to_email: str = ""
    subject: str = ""
    html_body: str = Field(..., min_length=1)
    tone: str = "Direct"
    doc_text: str | None = None
    doc_name: str | None = None
    draft_id: int | None = None


class AttachmentItem(BaseModel):
    filename: str
    content_type: str | None = None
    data_b64: str


class SendComposedRequest(BaseModel):
    to_email: str = Field(..., min_length=1)
    cc: str | None = None
    bcc: str | None = None
    subject: str = ""
    html_body: str = ""
    plain_body: str = ""
    draft_id: int | None = None
    attachments: list[AttachmentItem] = Field(default_factory=list)


class SendBulkRequest(BaseModel):
    recipients: list[str] = Field(..., min_length=1)
    cc: str | None = None
    bcc: str | None = None
    subject: str = ""
    html_body: str = ""
    plain_body: str = ""
    draft_id: int | None = None
    mode: str = "individual"
    attachments: list[AttachmentItem] = Field(default_factory=list)


@app.get("/api/health")
def health(request: Request) -> dict[str, Any]:
    cfg = load_env_config()
    return {
        "status": "ok",
        "model": cfg["groq_model"],
        "groq_configured": bool(cfg["groq_api_key"]),
        "google_oauth_configured": is_google_oauth_configured(),
        "google_redirect_uri": get_google_redirect_uri(request),
        "database_backend": "layerbase_postgres" if is_postgres_backend() else "sqlite",
        "email_configured": bool(cfg["email_address"] and cfg["email_app_password"]),
        "rag_skills": SKILLS_INDEX_INFO,
    }


@app.api_route(
    "/api/auth/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
)
async def proxy_better_auth(path: str, request: Request) -> Response:
    """Forward /api/auth/* requests to the Better Auth Node handler preserving cookies & redirects."""
    target_url = f"{get_better_auth_internal_url()}/api/auth/{path}"
    if request.url.query:
        target_url = f"{target_url}?{request.url.query}"

    excluded_req = {"host", "connection", "content-length"}
    fwd_headers = {
        k: v for k, v in request.headers.items() if k.lower() not in excluded_req
    }
    if "host" in request.headers and "x-forwarded-host" not in {
        k.lower() for k in fwd_headers
    }:
        fwd_headers["x-forwarded-host"] = request.headers["host"]
    if "x-forwarded-proto" not in {k.lower() for k in fwd_headers}:
        fwd_headers["x-forwarded-proto"] = request.url.scheme or "http"

    body = await request.body()
    try:
        upstream = requests.request(
            method=request.method,
            url=target_url,
            headers=fwd_headers,
            data=body if body else None,
            allow_redirects=False,
            timeout=25,
        )
    except requests.RequestException as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Better Auth service unavailable: {exc}",
        ) from exc

    excluded_resp = {"content-encoding", "transfer-encoding", "connection", "set-cookie"}
    resp = Response(
        content=upstream.content,
        status_code=upstream.status_code,
    )
    for k, v in upstream.headers.items():
        if k.lower() not in excluded_resp:
            resp.headers[k] = v

    raw_headers = getattr(upstream.raw, "headers", None)
    if raw_headers is not None and hasattr(raw_headers, "getlist"):
        for cookie_val in raw_headers.getlist("set-cookie"):
            resp.headers.append("set-cookie", cookie_val)
    elif "set-cookie" in upstream.headers:
        resp.headers.append("set-cookie", upstream.headers["set-cookie"])

    return resp


@app.get("/api/gmail-status")
def gmail_status(
    request: Request,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    sender_record = get_gmail_sender_record(request)
    return {
        "email": user.get("email"),
        "has_gmail_send": bool(sender_record and sender_record.get("has_gmail_send")),
    }


@app.get("/api/skills")
def get_skills(
    q: str | None = None,
    skill_name: str | None = None,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    info = ensure_skills_indexed()
    hits = search_skills_rag(q, skill_name=skill_name, top_k=4) if q else []
    return {"index": info, "matches": hits}


@app.post("/api/upload-doc")
async def upload_doc(
    file: UploadFile = File(...),
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    raw = await file.read()
    if len(raw) > 15 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File exceeds 15 MB limit")
    try:
        info = extract_attachment_context(file.filename or "document.txt", raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to process attachment: {exc}") from exc

    return {
        "filename": info["filename"],
        "is_image": bool(info.get("is_image", False)),
        "mime_type": info.get("mime_type"),
        "width": info.get("width"),
        "height": info.get("height"),
        "text": info["text"],
        "char_count": len(info["text"]),
    }


@app.get("/api/stats")
def stats(user: dict[str, Any] = Depends(require_current_user)) -> dict[str, int]:
    return get_stats(user_id=user["id"])


@app.get("/api/emails")
def get_emails(
    category: str | None = None,
    needs_reply: bool | None = None,
    limit: int = 50,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    rows = list_emails(
        category=category or None,
        needs_reply=needs_reply,
        limit=limit,
        user_id=user["id"],
    )
    return {"emails": rows}


@app.get("/api/drafts")
def get_drafts(
    status: str = "PENDING",
    limit: int = 50,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    rows = list_drafts(status=status or None, limit=limit, user_id=user["id"])
    return {"drafts": rows}


@app.post("/api/drafts")
def create_manual_draft(
    req: DraftCreateRequest,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    if not req.subject.strip() and not req.body.strip() and not req.to_email.strip():
        raise HTTPException(status_code=400, detail="Draft cannot be completely empty.")
    saved = create_draft(
        to_email=req.to_email.strip() or "recipient@example.com",
        subject=req.subject.strip() or "(No Subject)",
        body=req.body,
        user_id=user["id"],
    )
    log_action("SAVE_DRAFT", f"Saved Draft #{saved.get('id')} for {user['email']}")
    return {"draft": saved}


@app.patch("/api/drafts/{draft_id}")
def edit_draft(
    draft_id: int,
    req: DraftPatchRequest,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    existing = get_draft(draft_id, user_id=user["id"])
    if not existing:
        raise HTTPException(status_code=404, detail=f"Draft #{draft_id} not found")
    if existing["status"] != "PENDING":
        raise HTTPException(status_code=409, detail=f"Draft #{draft_id} is {existing['status']}")
    updated = update_draft(
        draft_id,
        to_email=req.to_email,
        subject=req.subject,
        body=req.body,
        user_id=user["id"],
    )
    return {"draft": updated}


@app.post("/api/drafts/{draft_id}/send")
def send_draft(
    draft_id: int,
    request: Request,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    sender_record = get_gmail_sender_record(request)
    if sender_record and not sender_record.get("has_gmail_send"):
        raise HTTPException(
            status_code=403,
            detail="Gmail send permission was not granted. Click 'Give Access' and check 'Send email on your behalf' on Google's consent screen.",
        )
    try:
        res = send_approved_draft(draft_id, user_id=user["id"], user_record=sender_record)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return res


@app.post("/api/drafts/{draft_id}/discard")
def remove_draft(
    draft_id: int,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    res = discard_draft(draft_id, user_id=user["id"])
    if "error" in res:
        raise HTTPException(status_code=404, detail=res["error"])
    return res


@app.post("/api/poll")
def poll_inbox(
    req: PollRequest,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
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
def generate_email_endpoint(
    req: GenerateRequest,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    effective_prompt = req.prompt.strip()
    if not effective_prompt and req.doc_text:
        effective_prompt = "Draft an email summarizing and communicating the key points from the attached document."
    if not effective_prompt:
        raise HTTPException(status_code=400, detail="Enter a prompt or attach a document.")

    try:
        bot = EmailAgent()
        generated = bot.generate_email(
            effective_prompt,
            tone=req.tone,
            mode=req.mode,
            doc_text=req.doc_text,
            doc_name=req.doc_name,
        )
        to_email = generated.get("to_email") or ""
        subject = generated.get("subject") or "Draft Email"
        html_body = generated.get("html_body") or ""
        skill_used = generated.get("skill_used")
        saved = create_draft(
            to_email=to_email or "recipient@example.com",
            subject=subject,
            body=html_body,
            user_id=user["id"],
        )
        log_action("GENERATE_EMAIL", f"Draft #{saved.get('id')} ({req.mode}, skill={skill_used})")
        return {
            "draft_id": saved.get("id"),
            "to_email": to_email,
            "subject": subject,
            "html_body": html_body,
            "skill_used": skill_used,
        }
    except InvalidPromptError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/humanize")
def humanize_email_endpoint(
    req: HumanizeRequest,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    try:
        bot = EmailAgent()
        rewritten = bot.humanize_email(req.subject, req.html_body)
        subject = rewritten.get("subject") or req.subject
        html_body = rewritten.get("html_body") or req.html_body
        skill_used = rewritten.get("skill_used") or "humanizer-zh"
        if req.draft_id:
            update_draft(req.draft_id, subject=subject, body=html_body, user_id=user["id"])
        return {"subject": subject, "html_body": html_body, "skill_used": skill_used}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/templates")
def get_templates_list(
    style: str | None = None,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    return {"templates": list_email_templates(style=style)}


@app.get("/api/templates/{style}/{slug}")
def get_single_template(
    style: str,
    slug: str,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    try:
        return get_email_template(f"{style}/{slug}")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/edit-draft")
def edit_draft_with_agent(
    req: EditDraftRequest,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    instruction = req.instruction.strip()
    if not instruction and req.doc_text:
        instruction = "Update and customize this email draft/template using the attached document's details."
    if not instruction:
        raise HTTPException(status_code=400, detail="Enter edit instructions or attach a document.")

    try:
        bot = EmailAgent()
        edited = bot.edit_email_draft(
            instruction=instruction,
            subject=req.subject,
            html_body=req.html_body,
            to_email=req.to_email,
            tone=req.tone,
            doc_text=req.doc_text,
            doc_name=req.doc_name,
        )
        new_to = edited.get("to_email") or req.to_email
        new_subject = edited.get("subject") or req.subject
        new_html = edited.get("html_body") or req.html_body
        changes_summary = edited.get("changes_summary") or "Updated draft"
        skill_used = edited.get("skill_used")

        draft_id = req.draft_id
        if draft_id and get_draft(draft_id, user_id=user["id"]):
            update_draft(
                draft_id,
                to_email=new_to or None,
                subject=new_subject,
                body=new_html,
                user_id=user["id"],
            )
        else:
            saved = create_draft(
                to_email=new_to or "recipient@example.com",
                subject=new_subject or "(No Subject)",
                body=new_html,
                user_id=user["id"],
            )
            draft_id = saved.get("id")

        log_action("EDIT_DRAFT_AI", f"Draft #{draft_id}: {changes_summary}")
        return {
            "draft_id": draft_id,
            "to_email": new_to,
            "subject": new_subject,
            "html_body": new_html,
            "changes_summary": changes_summary,
            "skill_used": skill_used,
        }
    except InvalidPromptError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _persist_sent_draft(
    user_id: str,
    to_email: str,
    subject: str,
    saved_body: str,
    draft_id: int | None,
) -> dict[str, Any] | None:
    if draft_id and get_draft(draft_id, user_id=user_id):
        update_draft(
            draft_id,
            to_email=to_email,
            subject=subject,
            body=saved_body,
            user_id=user_id,
        )
        return update_draft_status(draft_id, "SENT", user_id=user_id)
    created = create_draft(
        to_email=to_email,
        subject=subject or "(No Subject)",
        body=saved_body,
        user_id=user_id,
    )
    return update_draft_status(created["id"], "SENT", user_id=user_id)


def _parse_unique_recipients(raw_list: list[str]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in raw_list:
        for part in str(raw).replace(";", ",").replace("\n", ",").split(","):
            _, parsed = parseaddr(part.strip())
            addr = (parsed or part).strip()
            if not addr or "@" not in addr or "." not in addr.split("@", 1)[-1]:
                continue
            key = addr.lower()
            if key not in seen:
                seen.add(key)
                cleaned.append(addr)
    return cleaned


@app.post("/api/send")
def send_composed_endpoint(
    req: SendComposedRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    sender_record = get_gmail_sender_record(request)
    if sender_record and not sender_record.get("has_gmail_send"):
        raise HTTPException(
            status_code=403,
            detail="Gmail send permission was not granted. Click 'Give Access' and check 'Send email on your behalf' on Google's consent screen.",
        )
    try:
        smtp_res = send_email_for_user(
            user_record=sender_record,
            to_email=req.to_email,
            subject=req.subject or "(No Subject)",
            body=req.plain_body,
            cc=req.cc,
            bcc=req.bcc,
            html_body=req.html_body or None,
            attachments=[a.model_dump() for a in req.attachments] if req.attachments else None,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    saved_body = req.html_body or req.plain_body
    draft = _persist_sent_draft(
        user_id=user["id"],
        to_email=req.to_email,
        subject=req.subject or "(No Subject)",
        saved_body=saved_body,
        draft_id=req.draft_id,
    )
    log_action("SEND_EMAIL", f"Sent to {req.to_email} via {smtp_res.get('provider', 'smtp')}")
    return {"status": "SENT", "smtp": smtp_res, "draft": draft}


@app.post("/api/send-bulk")
def send_bulk_endpoint(
    req: SendBulkRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    sender_record = get_gmail_sender_record(request)
    if sender_record and not sender_record.get("has_gmail_send"):
        raise HTTPException(
            status_code=403,
            detail="Gmail send permission was not granted. Click 'Give Access' and check 'Send email on your behalf' on Google's consent screen.",
        )

    clean_recipients = _parse_unique_recipients(req.recipients)
    if not clean_recipients:
        raise HTTPException(status_code=400, detail="Enter at least one valid recipient email address.")
    if len(clean_recipients) > 100:
        raise HTTPException(status_code=400, detail="Maximum 100 recipients allowed per bulk send batch.")

    subj = req.subject or "(No Subject)"
    atts = [a.model_dump() for a in req.attachments] if req.attachments else None
    mode = (req.mode or "individual").strip().lower()
    sent_to: list[str] = []
    failed: list[dict[str, str]] = []

    if mode == "group":
        joined = ", ".join(clean_recipients)
        try:
            send_email_for_user(
                user_record=sender_record,
                to_email=joined,
                subject=subj,
                body=req.plain_body,
                cc=req.cc,
                bcc=req.bcc,
                html_body=req.html_body or None,
                attachments=atts,
            )
            sent_to = clean_recipients
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        for addr in clean_recipients:
            try:
                send_email_for_user(
                    user_record=sender_record,
                    to_email=addr,
                    subject=subj,
                    body=req.plain_body,
                    cc=req.cc,
                    bcc=req.bcc,
                    html_body=req.html_body or None,
                    attachments=atts,
                )
                sent_to.append(addr)
            except Exception as exc:
                failed.append({"email": addr, "error": str(exc)})

    if not sent_to:
        first_err = failed[0]["error"] if failed else "Failed to send bulk emails."
        raise HTTPException(status_code=400, detail=first_err)

    saved_body = req.html_body or req.plain_body
    draft = _persist_sent_draft(
        user_id=user["id"],
        to_email=", ".join(sent_to),
        subject=subj,
        saved_body=saved_body,
        draft_id=req.draft_id,
    )
    status_label = "SENT" if not failed else "PARTIAL"
    log_action("SEND_BULK", f"Bulk sent ({mode}) to {len(sent_to)} recipient(s), {len(failed)} failed")
    return {
        "status": status_label,
        "sent_count": len(sent_to),
        "failed_count": len(failed),
        "sent_to": sent_to,
        "failed": failed,
        "draft": draft,
    }


@app.post("/api/chat")
def chat_with_agent(
    req: ChatRequest,
    user: dict[str, Any] = Depends(require_current_user),
) -> dict[str, Any]:
    try:
        bot = EmailAgent()
        hist = [{"role": m.role, "content": m.content} for m in req.history]
        reply = bot.run(req.message, history=hist)
        return {"reply": reply, "stats": get_stats(user_id=user["id"])}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# Serve production React build when `frontend/dist` exists
DIST_DIR = ROOT_DIR / "frontend" / "dist"
if DIST_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(DIST_DIR), html=True), name="frontend")
