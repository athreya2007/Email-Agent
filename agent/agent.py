from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from groq import Groq

AGENT_DIR = Path(__file__).resolve().parent
ROOT_DIR = AGENT_DIR.parent
for p in (str(ROOT_DIR), str(AGENT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from database import create_draft, is_email_processed, log_action, save_email  # noqa: E402
from tools import TOOL_SCHEMAS, execute_tool, fetch_unread_emails, load_env_config  # noqa: E402

SYSTEM_PROMPT = """You are an autonomous Auto Email Agent powered by Groq.
You help the user triage their inbox, summarize unread emails, prioritize urgent messages,
and draft clear, polite email replies saved to SQLite.

Safety rules:
1. NEVER call `send_approved_draft` unless the user explicitly tells you to send a specific draft.
2. Always use `create_reply_draft` when proposing replies so the user can review them first.
3. Never fabricate email addresses, message IDs, or email contents."""


class EmailAgent:
    """Autonomous Groq-powered email triage & drafting agent."""

    def __init__(self, model: str | None = None) -> None:
        cfg = load_env_config()
        if not cfg["groq_api_key"]:
            raise RuntimeError(
                "GROQ_API_KEY not found. Set GROQ_API_KEY=... in your .env file."
            )
        self.client = Groq(api_key=cfg["groq_api_key"])
        self.model = model or cfg["groq_model"]

    def run(
        self,
        user_prompt: str,
        history: list[dict[str, str]] | None = None,
        max_steps: int = 8,
    ) -> str:
        """Run an autonomous tool-calling conversation turn with optional chat history."""
        messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
        if history:
            for h in history[-12:]:
                role = h.get("role", "")
                content = h.get("content", "")
                if role in {"user", "assistant"} and content:
                    messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": user_prompt})

        for _ in range(max_steps):
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=TOOL_SCHEMAS,
                tool_choice="auto",
                temperature=0.2,
            )
            msg = response.choices[0].message

            assistant_entry: dict[str, Any] = {
                "role": "assistant",
                "content": msg.content or "",
            }
            if msg.tool_calls:
                assistant_entry["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in msg.tool_calls
                ]
            messages.append(assistant_entry)

            if not msg.tool_calls:
                return (msg.content or "").strip()

            for tc in msg.tool_calls:
                tool_output = execute_tool(tc.function.name, tc.function.arguments)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": tool_output,
                    }
                )

        return "Reached maximum tool-calling steps before finalizing response."

    def triage_email(self, sender: str, subject: str, body: str) -> dict[str, Any]:
        """Classify an email and generate a draft reply (if needed) via strict JSON schema."""
        schema = {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["urgent", "action_required", "meeting", "fyi", "newsletter", "spam"],
                },
                "priority": {
                    "type": "string",
                    "enum": ["high", "medium", "low"],
                },
                "summary": {"type": "string"},
                "needs_reply": {"type": "boolean"},
                "reply_subject": {"type": ["string", "null"]},
                "reply_body": {"type": ["string", "null"]},
            },
            "required": [
                "category",
                "priority",
                "summary",
                "needs_reply",
                "reply_subject",
                "reply_body",
            ],
            "additionalProperties": False,
        }

        resp = self.client.chat.completions.create(
            model=self.model,
            temperature=0.1,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are an executive email triage assistant. Classify the email accurately, "
                        "write a 1-2 sentence summary, decide if a human reply is needed (`needs_reply`), "
                        "and ONLY when `needs_reply` is true, draft a concise, professional `reply_subject` "
                        "and `reply_body`."
                    ),
                },
                {
                    "role": "user",
                    "content": f"From: {sender}\nSubject: {subject}\n\nBody:\n{body[:6000]}",
                },
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "email_triage",
                    "strict": True,
                    "schema": schema,
                },
            },
        )
        content = resp.choices[0].message.content or "{}"
        return json.loads(content)

    def generate_email(self, prompt: str, tone: str = "Direct") -> dict[str, Any]:
        """Generate a ready-to-edit email draft (To, Subject, clean HTML body) from a prompt."""
        schema = {
            "type": "object",
            "properties": {
                "to_email": {"type": ["string", "null"]},
                "subject": {"type": "string"},
                "html_body": {"type": "string"},
            },
            "required": ["to_email", "subject", "html_body"],
            "additionalProperties": False,
        }

        resp = self.client.chat.completions.create(
            model=self.model,
            temperature=0.3,
            messages=[
                {
                    "role": "system",
                    "content": (
                        f"You are an expert email ghostwriter. Write an email in a '{tone}' tone based on the user's prompt.\n"
                        "Rules:\n"
                        "1. Extract a recipient email if mentioned in the prompt; otherwise return null for `to_email`.\n"
                        "2. Write a crisp, specific `subject` line.\n"
                        "3. Return `html_body` using clean semantic HTML paragraphs (`<p>...</p>`, `<strong>`, `<ul><li>`, `<br>`) "
                        "suitable for a rich-text compose editor. Do not include <html> or <body> wrapper tags."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "email_generation",
                    "strict": True,
                    "schema": schema,
                },
            },
        )
        return json.loads(resp.choices[0].message.content or "{}")

    def humanize_email(self, subject: str, html_body: str) -> dict[str, Any]:
        """Rewrite an email draft to sound natural, warm, and authentically human."""
        schema = {
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "html_body": {"type": "string"},
            },
            "required": ["subject", "html_body"],
            "additionalProperties": False,
        }

        resp = self.client.chat.completions.create(
            model=self.model,
            temperature=0.4,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Rewrite the email so it sounds natural, conversational, and genuinely human—removing robotic "
                        "AI phrasing while preserving all concrete facts, numbers, names, and intent. "
                        "Return clean HTML paragraphs (`<p>`, `<strong>`, `<ul><li>`, `<br>`) with no <html>/<body> wrappers."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Subject: {subject}\n\nCurrent Draft HTML:\n{html_body[:6000]}",
                },
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "email_humanize",
                    "strict": True,
                    "schema": schema,
                },
            },
        )
        return json.loads(resp.choices[0].message.content or "{}")

    def process_inbox(
        self,
        limit: int = 10,
        emails_override: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Fetch unread emails, triage each with Groq, store in SQLite, and draft replies."""
        if emails_override is not None:
            raw_emails = emails_override
        else:
            fetched = fetch_unread_emails(limit=limit)
            if not fetched.get("configured", True):
                return {"error": fetched.get("error"), "processed": 0, "drafts_created": 0}
            raw_emails = fetched.get("emails", [])

        processed = 0
        skipped = 0
        drafts_created = 0
        results: list[dict[str, Any]] = []

        for item in raw_emails:
            mid = item["message_id"]
            if is_email_processed(mid):
                skipped += 1
                continue

            triage = self.triage_email(
                sender=item["sender"],
                subject=item["subject"],
                body=item.get("body", ""),
            )

            saved = save_email(
                message_id=mid,
                thread_id=item.get("thread_id"),
                sender=item["sender"],
                recipient=item.get("recipient"),
                subject=item["subject"],
                body_preview=(item.get("body") or "")[:500],
                received_at=item.get("received_at"),
                category=triage["category"],
                priority=triage["priority"],
                summary=triage["summary"],
                needs_reply=triage["needs_reply"],
            )
            processed += 1
            log_action("TRIAGE_EMAIL", f"{triage['category']} ({triage['priority']})", saved.get("id"))

            draft_record = None
            if triage["needs_reply"] and triage.get("reply_body"):
                reply_subj = triage.get("reply_subject") or (
                    item["subject"]
                    if item["subject"].lower().startswith("re:")
                    else f"Re: {item['subject']}"
                )
                draft_record = create_draft(
                    email_id=saved.get("id"),
                    message_id=mid,
                    thread_id=item.get("thread_id"),
                    to_email=item["sender"],
                    subject=reply_subj,
                    body=triage["reply_body"],
                )
                drafts_created += 1
                log_action("CREATE_DRAFT", f"Draft #{draft_record.get('id')} created", saved.get("id"))

            results.append({"email": saved, "draft": draft_record})

        return {
            "processed": processed,
            "skipped": skipped,
            "drafts_created": drafts_created,
            "results": results,
        }
