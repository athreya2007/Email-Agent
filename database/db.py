from __future__ import annotations

import os
import queue
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from database.models import now_ist_iso

DATABASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = DATABASE_DIR.parent
DEFAULT_DB_PATH = DATABASE_DIR / "email_agent.db"
SCHEMA_PATH = DATABASE_DIR / "schema.sql"
POSTGRES_SCHEMA_PATH = DATABASE_DIR / "schema_postgres.sql"

_INITIALIZED_TARGETS: set[str] = set()
_PG_POOL: dict[str, queue.LifoQueue[Any]] = {}


def resolve_database_url(db_path: str | Path | None = None) -> str | None:
    """Return Layerbase/PostgreSQL URL if configured and no explicit SQLite db_path is forced."""
    if db_path is not None:
        return None
    raw = (os.getenv("LAYERBASE_DATABASE_URL") or os.getenv("DATABASE_URL") or "").strip()
    if not raw:
        return None
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://") :]
    if not raw.startswith("postgresql://"):
        return None
    if "sslmode=" not in raw:
        sep = "&" if "?" in raw else "?"
        raw = f"{raw}{sep}sslmode=require"
    return raw


def is_postgres_backend(db_path: str | Path | None = None) -> bool:
    return resolve_database_url(db_path) is not None


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    env_path = (os.getenv("DATABASE_PATH") or "").strip()
    return Path(env_path) if env_path else DEFAULT_DB_PATH


def _translate_sql(sql: str, is_pg: bool) -> str:
    if not is_pg:
        return sql
    return sql.replace("?", "%s")


class _DbCursor:
    def __init__(self, cur: Any, is_pg: bool) -> None:
        self._cur = cur
        self._is_pg = is_pg

    def fetchone(self) -> dict[str, Any] | None:
        row = self._cur.fetchone()
        if row is None:
            return None
        return dict(row)

    def fetchall(self) -> list[dict[str, Any]]:
        rows = self._cur.fetchall()
        return [dict(r) for r in rows]


class _DbSession:
    def __init__(self, conn: Any, is_pg: bool) -> None:
        self._conn = conn
        self.is_pg = is_pg

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> _DbCursor:
        translated = _translate_sql(sql, self.is_pg)
        if self.is_pg:
            cur = self._conn.cursor()
            cur.execute(translated, tuple(params))
            return _DbCursor(cur, is_pg=True)
        cur = self._conn.execute(translated, tuple(params))
        return _DbCursor(cur, is_pg=False)

    def executescript_statements(self, sql_text: str) -> None:
        if not self.is_pg:
            self._conn.executescript(sql_text)
            return
        for stmt in sql_text.split(";"):
            clean = stmt.strip()
            if not clean or clean.upper().startswith("PRAGMA "):
                continue
            self.execute(clean)


def _open_new_pg_conn(url: str) -> Any:
    """Open a fresh PostgreSQL / Layerbase connection with 1-time wake-up retry for idle hibernation."""
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            try:
                import psycopg
                from psycopg.rows import dict_row

                return psycopg.connect(url, row_factory=dict_row, connect_timeout=20)
            except ImportError:
                import psycopg2
                from psycopg2.extras import RealDictCursor

                return psycopg2.connect(url, cursor_factory=RealDictCursor, connect_timeout=20)
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(1.5)
    raise last_exc  # type: ignore[misc]


def _get_pg_pool(url: str) -> queue.LifoQueue[Any]:
    pool = _PG_POOL.get(url)
    if pool is None:
        pool = queue.LifoQueue(maxsize=5)
        _PG_POOL[url] = pool
    return pool


def _acquire_pg_conn(url: str) -> Any:
    """Reuse a healthy pooled PostgreSQL connection or open a new one."""
    pool = _get_pg_pool(url)
    while True:
        try:
            conn = pool.get_nowait()
        except queue.Empty:
            return _open_new_pg_conn(url)
        try:
            if getattr(conn, "closed", False):
                continue
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            conn.commit()
            return conn
        except Exception:
            try:
                conn.close()
            except Exception:
                pass


def _release_pg_conn(url: str, conn: Any, broken: bool = False) -> None:
    if broken or getattr(conn, "closed", False):
        try:
            conn.close()
        except Exception:
            pass
        return
    try:
        _get_pg_pool(url).put_nowait(conn)
    except queue.Full:
        try:
            conn.close()
        except Exception:
            pass


@contextmanager
def get_connection(db_path: str | Path | None = None) -> Iterator[_DbSession]:
    """Open a SQLite or pooled Layerbase PostgreSQL connection wrapped in a transaction."""
    pg_url = resolve_database_url(db_path)
    if pg_url:
        raw_conn = _acquire_pg_conn(pg_url)
        session = _DbSession(raw_conn, is_pg=True)
        broken = False
        try:
            yield session
            raw_conn.commit()
        except Exception:
            broken = True
            try:
                raw_conn.rollback()
            except Exception:
                pass
            raise
        finally:
            _release_pg_conn(pg_url, raw_conn, broken=broken)
        return

    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw_conn = sqlite3.connect(path)
    raw_conn.row_factory = sqlite3.Row
    raw_conn.execute("PRAGMA journal_mode=WAL;")
    raw_conn.execute("PRAGMA synchronous=NORMAL;")
    raw_conn.execute("PRAGMA busy_timeout=5000;")
    raw_conn.execute("PRAGMA foreign_keys=ON;")
    session = _DbSession(raw_conn, is_pg=False)
    try:
        yield session
        raw_conn.commit()
    except Exception:
        raw_conn.rollback()
        raise
    finally:
        raw_conn.close()


def init_db(db_path: str | Path | None = None, force: bool = False) -> None:
    """Initialize tables on Layerbase PostgreSQL or local SQLite."""
    pg_url = resolve_database_url(db_path)
    target_key = f"pg:{pg_url}" if pg_url else f"sqlite:{resolve_db_path(db_path)}"
    if not force and target_key in _INITIALIZED_TARGETS:
        return

    with get_connection(db_path) as conn:
        if conn.is_pg:
            ver_row = conn.execute("SELECT version() AS ver").fetchone()
            ver_str = str((ver_row or {}).get("ver") or "").lower()
            if "sqlite" in ver_str:
                conn.executescript_statements(SCHEMA_PATH.read_text(encoding="utf-8"))
            else:
                existing_tables = {
                    r["table_name"]
                    for r in conn.execute(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema = ?",
                        ("public",),
                    ).fetchall()
                }
                required_tables = {"users", "emails", "drafts", "rules", "action_logs"}
                if not required_tables.issubset(existing_tables):
                    conn.executescript_statements(POSTGRES_SCHEMA_PATH.read_text(encoding="utf-8"))
                for table in ("emails", "drafts"):
                    col_row = conn.execute(
                        "SELECT data_type FROM information_schema.columns WHERE table_schema = ? AND table_name = ? AND column_name = ? LIMIT 1",
                        ("public", table, "user_id"),
                    ).fetchone()
                    if not col_row:
                        conn.execute(
                            f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS user_id TEXT"
                        )
                    elif str(col_row.get("data_type") or "").lower() != "text":
                        conn.execute(
                            f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {table}_user_id_fkey"
                        )
                        conn.execute(
                            f"ALTER TABLE {table} ALTER COLUMN user_id TYPE TEXT USING user_id::text"
                        )
        else:
            conn.executescript_statements(SCHEMA_PATH.read_text(encoding="utf-8"))
            for table in ("emails", "drafts"):
                cols = {
                    row["name"]
                    for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
                if "user_id" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN user_id TEXT")

    _INITIALIZED_TARGETS.add(target_key)


def upsert_google_user(
    google_sub: str,
    email: str,
    name: str | None = None,
    picture: str | None = None,
    access_token: str | None = None,
    refresh_token: str | None = None,
    token_expiry: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create or update a Google-authenticated user record."""
    init_db(db_path)
    now_str = now_ist_iso()
    clean_sub = google_sub.strip()
    clean_email = email.strip().lower()
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            INSERT INTO users (
                google_sub, email, name, picture,
                access_token, refresh_token, token_expiry,
                created_at, last_login_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(google_sub) DO UPDATE SET
                email = excluded.email,
                name = COALESCE(excluded.name, users.name),
                picture = COALESCE(excluded.picture, users.picture),
                access_token = COALESCE(excluded.access_token, users.access_token),
                refresh_token = COALESCE(excluded.refresh_token, users.refresh_token),
                token_expiry = COALESCE(excluded.token_expiry, users.token_expiry),
                last_login_at = excluded.last_login_at
            RETURNING *
            """,
            (
                clean_sub,
                clean_email,
                name.strip() if name else None,
                picture.strip() if picture else None,
                access_token,
                refresh_token,
                token_expiry,
                now_str,
                now_str,
            ),
        ).fetchone()
    return row or {}


def get_user_by_id(user_id: int, db_path: str | Path | None = None) -> dict[str, Any] | None:
    """Return a user record by primary key."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        return conn.execute("SELECT * FROM users WHERE id = ? LIMIT 1", (user_id,)).fetchone()


def update_user_tokens(
    user_id: int,
    access_token: str,
    token_expiry: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Persist refreshed OAuth access token for a user."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        return conn.execute(
            "UPDATE users SET access_token = ?, token_expiry = ? WHERE id = ? RETURNING *",
            (access_token, token_expiry, user_id),
        ).fetchone()


def is_email_processed(message_id: str, db_path: str | Path | None = None) -> bool:
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT 1 AS found FROM emails WHERE message_id = ? LIMIT 1",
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
    user_id: str | int | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Insert or update a triaged email record."""
    init_db(db_path)
    now_str = now_ist_iso()
    clean_mid = message_id.strip()
    uid_val = str(user_id) if user_id is not None else None
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            INSERT INTO emails (
                user_id, message_id, thread_id, sender, recipient, subject, body_preview,
                received_at, category, priority, summary, needs_reply, is_read, processed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(message_id) DO UPDATE SET
                user_id = COALESCE(excluded.user_id, emails.user_id),
                category = excluded.category,
                priority = excluded.priority,
                summary = COALESCE(excluded.summary, emails.summary),
                needs_reply = excluded.needs_reply,
                is_read = excluded.is_read,
                processed_at = excluded.processed_at
            RETURNING *
            """,
            (
                uid_val,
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
        ).fetchone()
    return row or {}


def list_emails(
    category: str | None = None,
    needs_reply: bool | None = None,
    limit: int = 25,
    user_id: str | int | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    init_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []
    if user_id is not None:
        clauses.append("user_id = ?")
        params.append(str(user_id))
    if category:
        clauses.append("lower(category) = lower(?)")
        params.append(category.strip())
    if needs_reply is not None:
        clauses.append("needs_reply = ?")
        params.append(1 if needs_reply else 0)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with get_connection(db_path) as conn:
        return conn.execute(
            f"SELECT * FROM emails {where_sql} ORDER BY processed_at DESC, id DESC LIMIT ?",
            params,
        ).fetchall()


def get_email_by_id(
    email_id: int,
    user_id: str | int | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        if user_id is not None:
            return conn.execute(
                "SELECT * FROM emails WHERE id = ? AND user_id = ? LIMIT 1",
                (email_id, str(user_id)),
            ).fetchone()
        return conn.execute("SELECT * FROM emails WHERE id = ? LIMIT 1", (email_id,)).fetchone()


def create_draft(
    to_email: str,
    subject: str,
    body: str,
    email_id: int | None = None,
    message_id: str | None = None,
    thread_id: str | None = None,
    user_id: str | int | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create a pending reply draft (never auto-sent)."""
    init_db(db_path)
    now_str = now_ist_iso()
    uid_val = str(user_id) if user_id is not None else None
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            INSERT INTO drafts (
                user_id, email_id, message_id, thread_id, to_email, subject, body, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
            RETURNING *
            """,
            (uid_val, email_id, message_id, thread_id, to_email.strip(), subject.strip(), body, now_str, now_str),
        ).fetchone()
    return row or {}


def list_drafts(
    status: str | None = "PENDING",
    limit: int = 25,
    user_id: str | int | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    init_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []
    if user_id is not None:
        clauses.append("user_id = ?")
        params.append(str(user_id))
    if status:
        clauses.append("upper(status) = upper(?)")
        params.append(status.strip())
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with get_connection(db_path) as conn:
        return conn.execute(
            f"SELECT * FROM drafts {where_sql} ORDER BY id DESC LIMIT ?",
            params,
        ).fetchall()


def get_draft(
    draft_id: int,
    user_id: str | int | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        if user_id is not None:
            return conn.execute(
                "SELECT * FROM drafts WHERE id = ? AND user_id = ? LIMIT 1",
                (draft_id, str(user_id)),
            ).fetchone()
        return conn.execute("SELECT * FROM drafts WHERE id = ? LIMIT 1", (draft_id,)).fetchone()


def update_draft(
    draft_id: int,
    subject: str | None = None,
    body: str | None = None,
    to_email: str | None = None,
    user_id: str | int | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Update to_email/subject/body of an existing pending draft before sending."""
    init_db(db_path)
    now_str = now_ist_iso()
    with get_connection(db_path) as conn:
        if user_id is not None:
            current = conn.execute(
                "SELECT * FROM drafts WHERE id = ? AND user_id = ? LIMIT 1",
                (draft_id, str(user_id)),
            ).fetchone()
        else:
            current = conn.execute("SELECT * FROM drafts WHERE id = ? LIMIT 1", (draft_id,)).fetchone()
        if not current:
            return None
        new_to = to_email.strip() if to_email is not None else current["to_email"]
        new_subject = subject.strip() if subject is not None else current["subject"]
        new_body = body if body is not None else current["body"]
        return conn.execute(
            "UPDATE drafts SET to_email = ?, subject = ?, body = ?, updated_at = ? WHERE id = ? RETURNING *",
            (new_to, new_subject, new_body, now_str, draft_id),
        ).fetchone()


def update_draft_status(
    draft_id: int,
    status: str,
    body: str | None = None,
    user_id: str | int | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    init_db(db_path)
    now_str = now_ist_iso()
    with get_connection(db_path) as conn:
        if user_id is not None:
            existing = conn.execute(
                "SELECT id FROM drafts WHERE id = ? AND user_id = ? LIMIT 1",
                (draft_id, str(user_id)),
            ).fetchone()
            if not existing:
                return None
        if body is not None:
            return conn.execute(
                "UPDATE drafts SET status = ?, body = ?, updated_at = ? WHERE id = ? RETURNING *",
                (status.upper(), body, now_str, draft_id),
            ).fetchone()
        return conn.execute(
            "UPDATE drafts SET status = ?, updated_at = ? WHERE id = ? RETURNING *",
            (status.upper(), now_str, draft_id),
        ).fetchone()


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


def get_stats(user_id: str | int | None = None, db_path: str | Path | None = None) -> dict[str, int]:
    init_db(db_path)
    with get_connection(db_path) as conn:
        if user_id is not None:
            uid_val = str(user_id)
            total_emails = conn.execute(
                "SELECT COUNT(*) AS cnt FROM emails WHERE user_id = ?", (uid_val,)
            ).fetchone()["cnt"]
            needs_reply = conn.execute(
                "SELECT COUNT(*) AS cnt FROM emails WHERE user_id = ? AND needs_reply = 1", (uid_val,)
            ).fetchone()["cnt"]
            pending_drafts = conn.execute(
                "SELECT COUNT(*) AS cnt FROM drafts WHERE user_id = ? AND status = 'PENDING'", (uid_val,)
            ).fetchone()["cnt"]
            sent_drafts = conn.execute(
                "SELECT COUNT(*) AS cnt FROM drafts WHERE user_id = ? AND status = 'SENT'", (uid_val,)
            ).fetchone()["cnt"]
        else:
            total_emails = conn.execute("SELECT COUNT(*) AS cnt FROM emails").fetchone()["cnt"]
            needs_reply = conn.execute(
                "SELECT COUNT(*) AS cnt FROM emails WHERE needs_reply = 1"
            ).fetchone()["cnt"]
            pending_drafts = conn.execute(
                "SELECT COUNT(*) AS cnt FROM drafts WHERE status = 'PENDING'"
            ).fetchone()["cnt"]
            sent_drafts = conn.execute(
                "SELECT COUNT(*) AS cnt FROM drafts WHERE status = 'SENT'"
            ).fetchone()["cnt"]
    return {
        "total_emails": int(total_emails),
        "needs_reply": int(needs_reply),
        "pending_drafts": int(pending_drafts),
        "sent_drafts": int(sent_drafts),
    }
