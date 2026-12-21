from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parent
ROOT_DIR = AGENT_DIR.parent
for p in (str(ROOT_DIR), str(AGENT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from api import DEMO_EMAILS  # noqa: E402
from agent import EmailAgent  # noqa: E402
from database import get_stats, init_db, list_drafts, list_emails  # noqa: E402
from tools import discard_draft, load_env_config, send_approved_draft  # noqa: E402


def cmd_poll(limit: int, demo: bool) -> None:
    bot = EmailAgent()
    override = DEMO_EMAILS if demo else None
    report = bot.process_inbox(limit=limit, emails_override=override)
    if report.get("error"):
        print(f"Error: {report['error']}")
        return

    print(
        f"Processed: {report['processed']} | Skipped (seen): {report['skipped']} | "
        f"Drafts created: {report['drafts_created']}"
    )
    for item in report.get("results", []):
        em = item["email"]
        print(
            f"\n[{em['priority'].upper()} · {em['category']}] {em['subject']}\n"
            f"  From: {em['sender']}\n"
            f"  Summary: {em['summary']}"
        )
        if item["draft"]:
            d = item["draft"]
            print(f"  -> Draft #{d['id']} created (run `python agent/main.py drafts` to review/send)")


def cmd_inbox(category: str | None, needs_reply: bool, limit: int) -> None:
    rows = list_emails(
        category=category,
        needs_reply=True if needs_reply else None,
        limit=limit,
    )
    stats = get_stats()
    print(
        f"Inbox Stats -> Emails: {stats['total_emails']} | Needs Reply: {stats['needs_reply']} | "
        f"Pending Drafts: {stats['pending_drafts']} | Sent: {stats['sent_drafts']}\n"
    )
    if not rows:
        print("No emails stored yet. Run `python agent/main.py poll` (or `poll --demo`).")
        return

    for r in rows:
        reply_flag = " [NEEDS REPLY]" if r["needs_reply"] else ""
        print(
            f"[{r['id']}] [{r['priority'].upper()} · {r['category']}]{reply_flag} {r['subject']}\n"
            f"    From: {r['sender']}\n"
            f"    Summary: {r['summary'] or '-'}"
        )


def cmd_drafts() -> None:
    pending = list_drafts(status="PENDING")
    if not pending:
        print("No pending reply drafts.")
        return

    for d in pending:
        print(
            f"\n=== Draft #{d['id']} ===\n"
            f"To:      {d['to_email']}\n"
            f"Subject: {d['subject']}\n"
            f"Body:\n{d['body']}\n"
        )
        choice = input("Action: [s]end via SMTP, [d]iscard, [k]ip (default skip): ").strip().lower()
        if choice == "s":
            try:
                res = send_approved_draft(d["id"])
                print(res.get("error") or f"Sent draft #{d['id']}!")
            except Exception as exc:
                print(f"Failed to send draft #{d['id']}: {exc}")
        elif choice == "d":
            discard_draft(d["id"])
            print(f"Discarded draft #{d['id']}.")
        else:
            print("Skipped.")


def cmd_watch(interval: int, limit: int) -> None:
    bot = EmailAgent()
    print(f"Auto Email Agent watching inbox every {interval}s (Ctrl+C to stop)...")
    while True:
        try:
            report = bot.process_inbox(limit=limit)
            if report.get("error"):
                print(f"[watch] {report['error']}")
            elif report["processed"] > 0:
                print(
                    f"[watch] Processed {report['processed']} new email(s), "
                    f"created {report['drafts_created']} draft(s)."
                )
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\nStopped watching.")
            break


def cmd_chat(initial_prompt: str | None) -> None:
    bot = EmailAgent()
    if initial_prompt:
        print(bot.run(initial_prompt))
        return

    print("Auto Email Agent ready. Type a request (or 'exit' to quit):")
    while True:
        try:
            prompt = input("\nYou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            break
        if not prompt:
            continue
        if prompt.lower() in {"exit", "quit"}:
            break
        print(f"\nAgent> {bot.run(prompt)}")


def main() -> None:
    load_env_config()

    parser = argparse.ArgumentParser(description="Autonomous Python Email Agent (Groq + SQLite + IMAP/SMTP)")
    sub = parser.add_subparsers(dest="command", required=False)

    p_poll = sub.add_parser("poll", help="Fetch unread emails, triage via Groq, and draft replies")
    p_poll.add_argument("--limit", type=int, default=10)
    p_poll.add_argument("--demo", action="store_true", help="Test pipeline with 3 sample emails")

    p_inbox = sub.add_parser("inbox", help="View triaged emails stored in SQLite")
    p_inbox.add_argument("--category", type=str, default=None)
    p_inbox.add_argument("--needs-reply", action="store_true")
    p_inbox.add_argument("--limit", type=int, default=20)

    sub.add_parser("drafts", help="Review, approve/send, or discard pending reply drafts")

    p_watch = sub.add_parser("watch", help="Run autonomous polling loop in background")
    p_watch.add_argument("--interval", type=int, default=60, help="Poll interval in seconds")
    p_watch.add_argument("--limit", type=int, default=10)

    p_chat = sub.add_parser("chat", help="Talk to the Groq email assistant")
    p_chat.add_argument("--ask", type=str, default=None, help="Run a single prompt and exit")

    p_serve = sub.add_parser("serve", help="Start FastAPI backend (and React UI if built)")
    p_serve.add_argument("--host", type=str, default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.add_argument("--reload", action="store_true")

    args = parser.parse_args()
    if args.command != "serve":
        init_db()
    if args.command == "poll":
        cmd_poll(args.limit, args.demo)
    elif args.command == "inbox":
        cmd_inbox(args.category, args.needs_reply, args.limit)
    elif args.command == "drafts":
        cmd_drafts()
    elif args.command == "watch":
        cmd_watch(args.interval, args.limit)
    elif args.command == "serve":
        import shutil
        import socket
        import subprocess
        import uvicorn

        auth_proc = None
        auth_dir = ROOT_DIR / "auth-server"
        auth_port = int((load_env_config().get("better_auth_port") or "3001"))

        def _port_open(port: int) -> bool:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                return s.connect_ex(("127.0.0.1", port)) == 0

        if (auth_dir / "server.ts").exists() and not _port_open(auth_port):
            node_bin = shutil.which("node")
            if node_bin:
                auth_proc = subprocess.Popen([node_bin, "server.ts"], cwd=str(auth_dir))
                for _ in range(30):
                    if _port_open(auth_port):
                        break
                    time.sleep(0.25)

        try:
            uvicorn.run(
                "api:app",
                host=args.host,
                port=args.port,
                reload=args.reload,
                app_dir=str(AGENT_DIR),
                reload_dirs=[str(AGENT_DIR), str(ROOT_DIR / "database")] if args.reload else None,
            )
        finally:
            if auth_proc is not None and auth_proc.poll() is None:
                auth_proc.terminate()
                try:
                    auth_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    auth_proc.kill()
    elif args.command == "chat" or args.command is None:
        if args.command is None:
            print("Tip: subcommands available -> poll | inbox | drafts | watch | chat\n")
        cmd_chat(getattr(args, "ask", None))


if __name__ == "__main__":
    main()
