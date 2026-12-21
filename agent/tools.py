from __future__ import annotations

import base64
import email
import imaplib
import io
import json
import mimetypes
import os
import re
import shutil
import smtplib
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
from typing import Any

import requests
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
    update_draft,
    update_draft_status,
    update_user_tokens,
)
from rag import search_skills_rag  # noqa: E402

TEMPLATES_DIR = ROOT_DIR / "frontend" / "email_templates" / "templates-inlined"


def load_env_config() -> dict[str, str]:
    """Load .env and database/*.env credentials from project root."""
    for env_path in (ROOT_DIR / ".env", ROOT_DIR / "database" / "email-agent-credentials.env"):
        if env_path.exists():
            normalized_lines: list[str] = []
            for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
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
        "database_url": (os.getenv("LAYERBASE_DATABASE_URL") or os.getenv("DATABASE_URL") or "").strip(),
        "google_client_id": (os.getenv("GOOGLE_CLIENT_ID") or "").strip(),
        "google_client_secret": (os.getenv("GOOGLE_CLIENT_SECRET") or "").strip(),
        "google_redirect_uri": (os.getenv("GOOGLE_REDIRECT_URI") or "").strip(),
        "session_secret": (os.getenv("SESSION_SECRET") or "").strip(),
        "better_auth_secret": (os.getenv("BETTER_AUTH_SECRET") or os.getenv("SESSION_SECRET") or "").strip(),
        "better_auth_url": (os.getenv("BETTER_AUTH_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip(),
        "better_auth_internal_host": (os.getenv("BETTER_AUTH_INTERNAL_HOST") or "127.0.0.1").strip(),
        "better_auth_port": (os.getenv("BETTER_AUTH_PORT") or "3001").strip(),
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
            "Cannot send email: Sign in with Gmail (with send permission) or configure EMAIL_ADDRESS and EMAIL_APP_PASSWORD in .env."
        )

    msg, to_list, all_recipients = _build_email_message(
        from_addr=addr,
        to_email=to_email,
        subject=subject,
        body=body,
        in_reply_to=in_reply_to,
        cc=cc,
        bcc=bcc,
        html_body=html_body,
        attachments=attachments,
    )
    with smtplib.SMTP_SSL(cfg["smtp_host"], int(cfg["smtp_port"]), timeout=30) as smtp:
        smtp.login(addr, pwd)
        smtp.send_message(msg, to_addrs=all_recipients)

    return {"sent": True, "provider": "smtp", "to": ", ".join(to_list), "subject": subject}


def _clean_recipient_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    for part in raw.split(","):
        _, parsed = parseaddr(part.strip())
        if parsed:
            out.append(parsed)
    return out


def _build_email_message(
    from_addr: str,
    to_email: str,
    subject: str,
    body: str,
    in_reply_to: str | None = None,
    cc: str | None = None,
    bcc: str | None = None,
    html_body: str | None = None,
    attachments: list[dict[str, str]] | None = None,
) -> tuple[EmailMessage, list[str], list[str]]:
    to_list = _clean_recipient_list(to_email)
    if not to_list:
        raise RuntimeError("Recipient 'To' email address is required.")
    cc_list = _clean_recipient_list(cc)
    bcc_list = _clean_recipient_list(bcc)

    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = ", ".join(to_list)
    if cc_list:
        msg["Cc"] = ", ".join(cc_list)
    if bcc_list:
        msg["Bcc"] = ", ".join(bcc_list)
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

    return msg, to_list, to_list + cc_list + bcc_list


def refresh_google_access_token(user_record: dict[str, Any]) -> str:
    """Refresh an expired Gmail OAuth access token using the stored refresh_token."""
    cfg = load_env_config()
    refresh_token = (user_record.get("refresh_token") or "").strip()
    if not refresh_token or not cfg["google_client_id"] or not cfg["google_client_secret"]:
        raise RuntimeError("Gmail OAuth session expired. Please sign out and sign in with Gmail again.")

    resp = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": cfg["google_client_id"],
            "client_secret": cfg["google_client_secret"],
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError("Could not refresh Gmail authorization. Please sign in with Gmail again.")
    payload = resp.json()
    new_token = (payload.get("access_token") or "").strip()
    if not new_token:
        raise RuntimeError("Google token refresh did not return an access token.")
    expires_in = int(payload.get("expires_in") or 3600)
    expiry_iso = (datetime.now(timezone.utc) + timedelta(seconds=max(expires_in - 60, 0))).isoformat()
    if user_record.get("id"):
        update_user_tokens(int(user_record["id"]), new_token, expiry_iso)
    return new_token


def send_email_via_gmail_api(
    user_record: dict[str, Any],
    to_email: str,
    subject: str,
    body: str,
    in_reply_to: str | None = None,
    cc: str | None = None,
    bcc: str | None = None,
    html_body: str | None = None,
    attachments: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Send an email through the authenticated user's Gmail API."""
    from_addr = (user_record.get("email") or "").strip()
    if not from_addr:
        raise RuntimeError("Authenticated user email address is missing.")

    msg, to_list, _ = _build_email_message(
        from_addr=from_addr,
        to_email=to_email,
        subject=subject,
        body=body,
        in_reply_to=in_reply_to,
        cc=cc,
        bcc=bcc,
        html_body=html_body,
        attachments=attachments,
    )
    raw_b64url = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii").rstrip("=")

    access_token = (user_record.get("access_token") or "").strip()
    expiry_raw = (user_record.get("token_expiry") or "").strip()
    if expiry_raw:
        try:
            exp_dt = datetime.fromisoformat(expiry_raw)
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            if exp_dt <= datetime.now(timezone.utc) and user_record.get("refresh_token"):
                access_token = refresh_google_access_token(user_record)
        except ValueError:
            pass
    if not access_token:
        access_token = refresh_google_access_token(user_record)

    url = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
        json={"raw": raw_b64url},
        timeout=30,
    )
    if resp.status_code == 401 and user_record.get("refresh_token"):
        access_token = refresh_google_access_token(user_record)
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
            json={"raw": raw_b64url},
            timeout=30,
        )

    if not resp.ok:
        detail = ""
        try:
            detail = resp.json().get("error", {}).get("message", "")
        except Exception:
            detail = resp.text[:200]
        raise RuntimeError(f"Gmail API send failed ({resp.status_code}): {detail or 'Check Gmail send permission.'}")

    data = resp.json()
    return {
        "sent": True,
        "provider": "gmail_api",
        "id": data.get("id"),
        "threadId": data.get("threadId"),
        "to": ", ".join(to_list),
        "subject": subject,
    }


def send_email_for_user(
    user_record: dict[str, Any] | None,
    to_email: str,
    subject: str,
    body: str,
    in_reply_to: str | None = None,
    cc: str | None = None,
    bcc: str | None = None,
    html_body: str | None = None,
    attachments: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Send via authenticated Gmail OAuth token when available, falling back to SMTP."""
    if user_record and (user_record.get("access_token") or user_record.get("refresh_token")):
        return send_email_via_gmail_api(
            user_record=user_record,
            to_email=to_email,
            subject=subject,
            body=body,
            in_reply_to=in_reply_to,
            cc=cc,
            bcc=bcc,
            html_body=html_body,
            attachments=attachments,
        )
    return send_email_via_smtp(
        to_email=to_email,
        subject=subject,
        body=body,
        in_reply_to=in_reply_to,
        cc=cc,
        bcc=bcc,
        html_body=html_body,
        attachments=attachments,
    )


def send_approved_draft(
    draft_id: int,
    user_id: int | None = None,
    user_record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send a pending draft from SQLite via Gmail API / SMTP and mark it SENT."""
    draft = get_draft(draft_id, user_id=user_id)
    if not draft:
        return {"error": f"Draft #{draft_id} not found"}
    if draft["status"] != "PENDING":
        return {"error": f"Draft #{draft_id} is already {draft['status']}"}

    result = send_email_for_user(
        user_record=user_record,
        to_email=draft["to_email"],
        subject=draft["subject"],
        body=draft["body"],
        in_reply_to=draft.get("message_id"),
    )
    updated = update_draft_status(draft_id, "SENT", user_id=user_id)
    log_action("SEND_DRAFT", f"Sent draft #{draft_id} to {draft['to_email']}", draft.get("email_id"))
    return {"status": "SENT", "draft": updated, "smtp": result}


def discard_draft(draft_id: int, user_id: int | None = None) -> dict[str, Any]:
    """Mark a pending draft as DISCARDED."""
    draft = get_draft(draft_id, user_id=user_id)
    if not draft:
        return {"error": f"Draft #{draft_id} not found"}
    updated = update_draft_status(draft_id, "DISCARDED", user_id=user_id)
    log_action("DISCARD_DRAFT", f"Discarded draft #{draft_id}", draft.get("email_id"))
    return {"status": "DISCARDED", "draft": updated}


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def _ocr_image_windows(image_path: Path) -> str:
    """Extract text from an image using built-in Windows WinRT OCR (zero external deps)."""
    if sys.platform != "win32":
        return ""
    ps_script = r"""
param([string]$ImgPath)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { exit 0 }
$res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
Write-Output $res.Text
"""
    ps_path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8") as tf:
            tf.write(ps_script)
            ps_path = Path(tf.name)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_path), str(image_path)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        return (proc.stdout or "").strip() if proc.returncode == 0 else ""
    except Exception:
        return ""
    finally:
        if ps_path:
            ps_path.unlink(missing_ok=True)


def _describe_image_with_vision_api(raw_bytes: bytes, mime_type: str) -> str:
    """Use optional GROQ_VISION_MODEL or GEMINI_API_KEY if configured in .env."""
    cfg = load_env_config()
    vision_model = (os.getenv("GROQ_VISION_MODEL") or "").strip()
    if vision_model and cfg["groq_api_key"]:
        try:
            from groq import Groq

            b64 = base64.b64encode(raw_bytes).decode("ascii")
            client = Groq(api_key=cfg["groq_api_key"])
            resp = client.chat.completions.create(
                model=vision_model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": "Transcribe all visible text accurately and briefly describe any key visual context needed to draft or edit an email.",
                            },
                            {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
                        ],
                    }
                ],
                max_completion_tokens=1024,
            )
            txt = (resp.choices[0].message.content or "").strip()
            if txt:
                return txt
        except Exception:
            pass

    gemini_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if gemini_key:
        try:
            import google.generativeai as genai
            from PIL import Image

            genai.configure(api_key=gemini_key)
            model = genai.GenerativeModel("gemini-2.0-flash")
            pil_img = Image.open(io.BytesIO(raw_bytes))
            resp = model.generate_content(
                [
                    "Transcribe all visible text accurately and briefly describe key visual details needed to draft or edit an email.",
                    pil_img,
                ]
            )
            txt = (getattr(resp, "text", "") or "").strip()
            if txt:
                return txt
        except Exception:
            pass

    return ""


def extract_image_context(filename: str, raw_bytes: bytes, max_chars: int = 16000) -> dict[str, Any]:
    """Inspect an uploaded image, extract text via Vision API or local OCR, and return metadata."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            width, height = img.size
            fmt = (img.format or Path(filename).suffix.lstrip(".") or "PNG").upper()
            rgb_buf = io.BytesIO()
            img.convert("RGB").save(rgb_buf, format="PNG")
            png_bytes = rgb_buf.getvalue()
    except Exception as exc:
        raise ValueError(f"Could not read image '{filename}': {exc}") from exc

    mime_type = mimetypes.guess_type(filename)[0] or "image/png"
    extracted = _describe_image_with_vision_api(png_bytes, "image/png")

    if not extracted:
        tmp_img = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tf.write(png_bytes)
                tmp_img = Path(tf.name)
            extracted = _ocr_image_windows(tmp_img)
            if not extracted and shutil.which("tesseract"):
                proc = subprocess.run(
                    ["tesseract", str(tmp_img), "stdout"],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                if proc.returncode == 0:
                    extracted = (proc.stdout or "").strip()
        finally:
            if tmp_img:
                tmp_img.unlink(missing_ok=True)

    header = f"[Attached Image: {filename} | {fmt} {width}x{height}]"
    full_text = f"{header}\nExtracted Text:\n{extracted}" if extracted else (
        f"{header}\n(No readable text detected via OCR; reference the image context from the user's prompt.)"
    )
    return {
        "filename": filename,
        "is_image": True,
        "mime_type": mime_type,
        "width": width,
        "height": height,
        "text": full_text[:max_chars],
        "ocr_text": extracted[:max_chars],
    }


def extract_attachment_context(filename: str, raw_bytes: bytes, max_chars: int = 16000) -> dict[str, Any]:
    """Extract readable context from either a document (.pdf/.docx/.txt/...) or image (.png/.jpg/...)."""
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        return extract_image_context(filename, raw_bytes, max_chars=max_chars)
    text = extract_document_text(filename, raw_bytes, max_chars=max_chars)
    return {
        "filename": filename,
        "is_image": False,
        "mime_type": mimetypes.guess_type(filename)[0] or "application/octet-stream",
        "text": text,
    }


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
            f"Unsupported file type '{ext}'. Supported docs: .pdf, .docx, .txt, .md, .csv, .json | images: .png, .jpg, .jpeg, .webp, .gif"
        )

    cleaned = text.strip()
    if not cleaned:
        raise ValueError(f"No readable text found inside '{filename}'.")
    return cleaned[:max_chars]


SAMPLE_TEMPLATE_DATA: dict[str, str] = {
    "name": "Maya Chen",
    "username": "maya.chen",
    "email_address": "maya.chen@acme.io",
    "commenter_name": "Arjun Mehta",
    "invite_sender_name": "Bala Dev",
    "invite_sender_organization_name": "NovaFlow",
    "body": "Looks great! Let's include the updated Q1 API latency numbers before Thursday's sync.",
    "timestamp": "Dec 21, 2026 at 11:45 AM IST",
    "date": "Dec 21, 2026",
    "due_date": "Dec 28, 2026",
    "purchase_date": "Dec 21, 2026",
    "expiration_date": "Dec 28, 2026",
    "trial_start_date": "Dec 21, 2026",
    "trial_end_date": "Jan 04, 2027",
    "trial_length": "14",
    "invoice_id": "INV-2026-104",
    "receipt_id": "RCPT-2026-892",
    "total": "$49.00",
    "amount": "$49.00",
    "description": "NovaFlow Pro Plan (Monthly)",
    "value": "Active",
    "credit_card_brand": "Visa",
    "credit_card_last_four": "4242",
    "operating_system": "macOS 15",
    "browser_name": "Chrome 131",
    "attachment_name": "Q1_Benchmarks_Summary.pdf",
    "attachment_size": "248 KB",
    "attachment_type": "PDF Document",
    "attachment_url": "https://app.novaflow.io/files/Q1_Benchmarks_Summary.pdf",
    "action_url": "https://app.novaflow.io/dashboard",
    "login_url": "https://app.novaflow.io/login",
    "billing_url": "https://app.novaflow.io/billing",
    "invoice_url": "https://app.novaflow.io/invoices/INV-2026-104",
    "export_url": "https://app.novaflow.io/export",
    "close_account_url": "https://app.novaflow.io/account/close",
    "trial_extension_url": "https://app.novaflow.io/billing/extend",
    "feedback_url": "https://app.novaflow.io/feedback",
    "notifications_url": "https://app.novaflow.io/settings/notifications",
    "live_chat_url": "https://novaflow.io/chat",
    "help_url": "https://docs.novaflow.io",
    "support_url": "https://novaflow.io/support",
    "support_email": "support@novaflow.io",
    "something": "Pro Workspace",
}


def _render_sample_template(content: str, is_html: bool = False) -> str:
    """Populate Mustache loops, variables, and bracket placeholders with realistic sample data."""
    if not content:
        return content

    out = content

    # Expand invoice/receipt line-item loops into 2 realistic sample rows
    def _expand_line_items(m: re.Match[str]) -> str:
        block = m.group(1)
        items = [
            ("NovaFlow Pro Plan (Monthly)", "$39.00"),
            ("Extra Team Seat Pack (x2)", "$10.00"),
        ]
        rendered_rows: list[str] = []
        for desc, amt in items:
            row = re.sub(r"\{\{\s*description\s*\}\}", desc, block)
            row = re.sub(r"\{\{\s*amount\s*\}\}", amt, row)
            rendered_rows.append(row)
        return "".join(rendered_rows)

    out = re.sub(
        r"\{\{#each\s+(?:invoice_details|receipt_details)\s*\}\}(.*?)\{\{/each\}\}",
        _expand_line_items,
        out,
        flags=re.DOTALL,
    )

    # Strip remaining Mustache block tags ({{#attachment_details}}, {{#each . }}, {{/each}}, etc.)
    out = re.sub(r"\{\{[#/][^}]+\}\}", "", out)

    # Replace all {{variable}} placeholders (including whitespace variants)
    def _replace_var(m: re.Match[str]) -> str:
        key = m.group(1).strip()
        return SAMPLE_TEMPLATE_DATA.get(key, key.replace("_", " ").title())

    out = re.sub(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}", _replace_var, out)

    # Replace human-readable bracket placeholders without touching <!--[if mso]>
    bracket_replacements = {
        "[Product Name]": "NovaFlow",
        "[Company Name, LLC]": "NovaFlow Inc.",
        "[Sender Name]": "Bala",
        "[Credit Card Statement Name]": "NOVAFLOW*PRO",
        "[email address]": "maya.chen@acme.io",
        "1234 Street Rd.": "548 Market St.",
        "Suite 1234": "San Francisco, CA",
    }
    for token, val in bracket_replacements.items():
        out = out.replace(token, val)

    if is_html:
        # Keep iframe preview crisp light mode matching the BalaDev dashboard
        out = out.replace("prefers-color-scheme: dark", "prefers-color-scheme: not all")
        out = out.replace("light dark", "light")
        out = out.replace("https://example.com", "https://novaflow.io")

    return out


def _extract_placeholders(text: str) -> list[str]:
    mustache = re.findall(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}", text)
    brackets = re.findall(r"\[([A-Za-z0-9 _./-]{2,35})\]", text)
    seen: list[str] = []
    for item in mustache + brackets:
        if item not in seen and item.lower() not in {"if mso", "endif"}:
            seen.append(item)
    return seen


def _default_subject_for_slug(slug: str) -> str:
    titles = {
        "welcome": "Welcome to NovaFlow!",
        "invoice": "Your NovaFlow invoice (#INV-2026-104) is ready",
        "receipt": "Your payment receipt from NovaFlow",
        "dunning": "Action required: Payment issue for NovaFlow",
        "trial-expiring": "Your NovaFlow trial is ending soon",
        "trial-expired": "Your NovaFlow trial has expired",
        "password-reset": "Reset your NovaFlow password",
        "password-reset-help": "Need help resetting your NovaFlow password?",
        "user-invitation": "You're invited to join NovaFlow",
        "comment-notification": "New comment from Arjun Mehta on NovaFlow",
        "example": "Update from NovaFlow",
    }
    return titles.get(slug, slug.replace("-", " ").title())


def list_email_templates(style: str | None = None) -> list[dict[str, Any]]:
    """List available HTML/text email templates from frontend/email_templates/templates-inlined."""
    if not TEMPLATES_DIR.is_dir():
        return []

    templates: list[dict[str, Any]] = []
    for style_dir in sorted(TEMPLATES_DIR.iterdir()):
        if not style_dir.is_dir():
            continue
        cur_style = style_dir.name
        if style and cur_style.lower() != style.strip().lower():
            continue
        for tpl_dir in sorted(style_dir.iterdir()):
            if not tpl_dir.is_dir():
                continue
            html_path = tpl_dir / "content.html"
            txt_path = tpl_dir / "content.txt"
            if not html_path.exists():
                continue
            raw_txt = txt_path.read_text(encoding="utf-8", errors="replace") if txt_path.exists() else ""
            raw_html = html_path.read_text(encoding="utf-8", errors="replace")
            rendered_txt = _render_sample_template(raw_txt, is_html=False)
            preview = " ".join(rendered_txt.split())[:180]
            slug = tpl_dir.name
            templates.append(
                {
                    "id": f"{cur_style}/{slug}",
                    "style": cur_style,
                    "slug": slug,
                    "name": slug.replace("-", " ").title(),
                    "subject_hint": _default_subject_for_slug(slug),
                    "placeholders": _extract_placeholders(raw_txt or raw_html)[:14],
                    "text_preview": preview,
                }
            )
    return templates


def get_email_template(template_id: str) -> dict[str, Any]:
    """Return full sample-rendered HTML, plain text, and metadata for a template_id like 'basic/welcome'."""
    parts = [p for p in template_id.strip().strip("/").split("/") if p]
    if len(parts) != 2:
        raise ValueError("template_id must be in the form '<style>/<slug>', e.g. 'basic/welcome'")
    style, slug = parts
    tpl_dir = (TEMPLATES_DIR / style / slug).resolve()
    if not str(tpl_dir).startswith(str(TEMPLATES_DIR.resolve())) or not tpl_dir.is_dir():
        raise FileNotFoundError(f"Template '{template_id}' not found")

    html_path = tpl_dir / "content.html"
    txt_path = tpl_dir / "content.txt"
    raw_html = html_path.read_text(encoding="utf-8", errors="replace") if html_path.exists() else ""
    raw_txt = txt_path.read_text(encoding="utf-8", errors="replace") if txt_path.exists() else ""
    return {
        "id": f"{style}/{slug}",
        "style": style,
        "slug": slug,
        "name": slug.replace("-", " ").title(),
        "subject_hint": _default_subject_for_slug(slug),
        "placeholders": _extract_placeholders(raw_txt or raw_html),
        "html": _render_sample_template(raw_html, is_html=True),
        "text": _render_sample_template(raw_txt, is_html=False),
    }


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
    {
        "type": "function",
        "function": {
            "name": "list_email_templates",
            "description": "List available HTML email templates (styles: basic, basic-full, plain).",
            "parameters": {
                "type": "object",
                "properties": {
                    "style": {"type": "string", "description": "Optional style filter: basic, basic-full, plain"}
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_email_template",
            "description": "Fetch the full HTML, text, and placeholders for a template ID such as 'basic/welcome'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "template_id": {"type": "string", "description": "Template ID '<style>/<slug>', e.g. 'basic/welcome'"}
                },
                "required": ["template_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_existing_draft",
            "description": "Edit/update an existing PENDING draft in SQLite (to_email, subject, and/or HTML/text body).",
            "parameters": {
                "type": "object",
                "properties": {
                    "draft_id": {"type": "integer"},
                    "to_email": {"type": "string"},
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                },
                "required": ["draft_id"],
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
        "list_email_templates": lambda a: {"templates": list_email_templates(style=a.get("style"))},
        "get_email_template": lambda a: get_email_template(template_id=a["template_id"]),
        "update_existing_draft": lambda a: {
            "draft": update_draft(
                draft_id=int(a["draft_id"]),
                to_email=a.get("to_email"),
                subject=a.get("subject"),
                body=a.get("body"),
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
