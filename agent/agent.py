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
from rag import search_skills_rag  # noqa: E402
from tools import TOOL_SCHEMAS, execute_tool, fetch_unread_emails, load_env_config  # noqa: E402

SYSTEM_PROMPT = """You are an autonomous Auto Email Agent powered by Groq.
You help the user triage their inbox, summarize unread emails, prioritize urgent messages,
and draft clear, polite email replies saved to SQLite.

You also have a RAG tool `search_skills_rag` containing specialized skills:
- `emails`: email marketing, sequence templates, lifecycle & copywriting guidelines.
- `humanizer-zh`: removing AI tells, preserving facts/certainty, and making text sound natural.
- `recipe-draft-email-from-doc`: drafting an email directly from document content.
Call `search_skills_rag` whenever the user asks for marketing copy, document-based drafting, or humanizing.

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

    def generate_email(
        self,
        prompt: str,
        tone: str = "Direct",
        mode: str = "standard",
        doc_text: str | None = None,
        doc_name: str | None = None,
    ) -> dict[str, Any]:
        """Generate a ready-to-edit email draft, grounding in RAG skills when requested."""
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

        skills_used: list[str] = []
        rag_sections: list[str] = []

        if doc_text:
            skills_used.append("recipe-draft-email-from-doc")
            doc_hits = search_skills_rag(
                query=f"draft email from document {prompt}",
                skill_name="recipe-draft-email-from-doc",
                top_k=3,
            )
            rag_sections.extend(h["content"] for h in doc_hits)

        if mode == "marketing":
            skills_used.append("emails")
            mkt_hits = search_skills_rag(
                query=f"marketing email sequence copy guidelines subject line CTA {prompt}",
                skill_name="emails",
                top_k=5,
            )
            rag_sections.extend(h["content"] for h in mkt_hits)

        rag_context = "\n\n---\n\n".join(rag_sections)
        system_parts = [
            f"You are an expert email ghostwriter. Write an email in a '{tone}' tone based on the user's request.",
            "Rules:",
            "1. Extract a recipient email if mentioned; otherwise return null for `to_email`.",
            "2. Write a crisp, specific `subject` line.",
            "3. Return `html_body` using clean semantic HTML paragraphs (`<p>...</p>`, `<strong>`, `<ul><li>`, `<br>`) "
            "suitable for a rich-text compose editor. Do not include <html> or <body> wrapper tags.",
        ]

        if mode == "marketing":
            system_parts.append(
                "4. MARKETING SKILL ACTIVE (`emails`): Follow the retrieved email marketing & copywriting guidelines "
                "(one clear purpose & CTA, conversational tone, strong 40-60 char subject line, no AI tells like 'it's not X, it's Y')."
            )
        if doc_text:
            system_parts.append(
                "5. DOCUMENT RECIPE ACTIVE (`recipe-draft-email-from-doc`): Read the attached document content carefully "
                "and draft the email directly from its key points and facts without inventing unsupported details."
            )
        if rag_context:
            system_parts.append(f"\nRetrieved Skill Guidelines (RAG):\n{rag_context[:6500]}")

        user_content = prompt
        if doc_text:
            label = doc_name or "uploaded_document"
            user_content = f"Prompt: {prompt}\n\nAttached Document ({label}):\n{doc_text[:12000]}"

        resp = self.client.chat.completions.create(
            model=self.model,
            temperature=0.3,
            messages=[
                {"role": "system", "content": "\n".join(system_parts)},
                {"role": "user", "content": user_content},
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
        out = json.loads(resp.choices[0].message.content or "{}")
        out["skill_used"] = ", ".join(skills_used) if skills_used else None
        return out

    def humanize_email(self, subject: str, html_body: str) -> dict[str, Any]:
        """Rewrite an email draft using the `humanizer-zh` RAG skill to sound naturally human."""
        schema = {
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "html_body": {"type": "string"},
            },
            "required": ["subject", "html_body"],
            "additionalProperties": False,
        }

        rag_hits = search_skills_rag(
            query="编辑约束 保留信息 去除模板化表达 不是X而是Y 起跑式铺垫 AI高频词 自然表达",
            skill_name="humanizer-zh",
            top_k=5,
        )
        rag_context = "\n\n---\n\n".join(h["content"] for h in rag_hits)

        resp = self.client.chat.completions.create(
            model=self.model,
            temperature=0.35,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are applying the `humanizer-zh` skill to humanize this email draft. "
                        "Keep the exact same language as the input email (English if input is English, Chinese if input is Chinese).\n"
                        "Core constraints from `humanizer-zh`:\n"
                        "1. Preserve all facts, numbers, names, dates, and level of certainty (never invent details or strengthen claims).\n"
                        "2. Remove robotic AI tells, hollow filler, 'not X, but Y' false contrasts, hype, and stiff template phrasing.\n"
                        "3. Return clean HTML paragraphs (`<p>`, `<strong>`, `<ul><li>`, `<br>`) with no <html>/<body> wrappers.\n\n"
                        f"Retrieved `humanizer-zh` Skill Rules (RAG):\n{rag_context[:6500]}"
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
        out = json.loads(resp.choices[0].message.content or "{}")
        out["skill_used"] = "humanizer-zh"
        return out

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
