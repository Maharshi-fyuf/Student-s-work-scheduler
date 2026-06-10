from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from models import EmailAnalysis, ExtractedTask
from priority import PRIORITY_SCORES


logger = logging.getLogger(__name__)


BRIEFING_WEIGHTS = PRIORITY_SCORES
LAST_SUCCESSFUL_SYNC_KEY = "last_successful_sync"


def connect(database_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(database_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task TEXT NOT NULL,
            deadline TEXT,
            priority TEXT NOT NULL,
            source_email_id TEXT NOT NULL,
            source_email_subject TEXT,
            source_email_sender TEXT,
            source_email_date TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(task, deadline, source_email_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS email_summaries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email_id TEXT NOT NULL UNIQUE,
            subject TEXT,
            sender TEXT,
            email_date TEXT,
            category TEXT NOT NULL,
            confidence REAL NOT NULL,
            summary TEXT,
            reason TEXT,
            raw_response TEXT,
            task_count INTEGER NOT NULL DEFAULT 0,
            tasks_saved INTEGER NOT NULL DEFAULT 0,
            duration_seconds REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS app_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_briefings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            briefing_date TEXT NOT NULL UNIQUE,
            content TEXT NOT NULL,
            source_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_email_id TEXT NOT NULL,
            task TEXT NOT NULL,
            deadline TEXT NOT NULL,
            priority_score INTEGER NOT NULL,
            notification_channel TEXT NOT NULL,
            status TEXT NOT NULL,
            sent_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(source_email_id, task, deadline, notification_channel)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            processed_count INTEGER NOT NULL DEFAULT 0,
            tasks_created INTEGER NOT NULL DEFAULT 0,
            failure_count INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    _add_column_if_missing(
        conn, "tasks", "category", "TEXT NOT NULL DEFAULT 'Assignment'"
    )
    _add_column_if_missing(
        conn, "tasks", "priority_score", "INTEGER NOT NULL DEFAULT 0"
    )
    _add_column_if_missing(conn, "tasks", "confidence", "REAL NOT NULL DEFAULT 0")
    _add_column_if_missing(
        conn, "email_summaries", "priority_score", "INTEGER NOT NULL DEFAULT 0"
    )
    _add_column_if_missing(
        conn, "email_summaries", "tasks_saved", "INTEGER NOT NULL DEFAULT 0"
    )
    _add_column_if_missing(
        conn, "email_summaries", "duration_seconds", "REAL NOT NULL DEFAULT 0"
    )
    conn.commit()


def get_last_successful_sync(conn: sqlite3.Connection) -> str | None:
    return get_app_state(conn, LAST_SUCCESSFUL_SYNC_KEY)


def get_app_state(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute(
        "SELECT value FROM app_state WHERE key = ?",
        (key,),
    ).fetchone()
    return row["value"] if row else None


def set_last_successful_sync(conn: sqlite3.Connection, value: str) -> None:
    set_app_state(conn, LAST_SUCCESSFUL_SYNC_KEY, value)


def set_app_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO app_state (key, value, updated_at)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value,
            updated_at = excluded.updated_at
        """,
        (key, value),
    )
    conn.commit()


def get_processed_email_ids(conn: sqlite3.Connection) -> set[str]:
    return {
        row["email_id"]
        for row in conn.execute("SELECT email_id FROM email_summaries").fetchall()
    }


def generate_daily_briefing(conn: sqlite3.Connection) -> sqlite3.Row:
    today = datetime.now(timezone.utc).date().isoformat()
    rows = conn.execute(
        """
        SELECT
            category,
            priority_score,
            confidence,
            summary,
            reason,
            subject,
            task_count,
            tasks_saved,
            email_date,
            created_at
        FROM email_summaries
        WHERE category NOT IN ('Ignore', 'Spam', 'Timeout', 'Processing failed')
        ORDER BY created_at DESC
        LIMIT 50
        """
    ).fetchall()
    ranked = sorted(
        rows,
        key=lambda row: (
            BRIEFING_WEIGHTS.get(row["category"], 0),
            float(row["confidence"] or 0),
            row["created_at"],
        ),
        reverse=True,
    )
    content = _briefing_content(ranked[:10])
    conn.execute(
        """
        INSERT INTO daily_briefings (briefing_date, content, source_count, created_at)
        VALUES (?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(briefing_date) DO UPDATE SET
            content = excluded.content,
            source_count = excluded.source_count,
            created_at = excluded.created_at
        """,
        (today, content, len(ranked)),
    )
    conn.commit()
    return fetch_latest_briefing(conn)


def fetch_latest_briefing(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT id, briefing_date, content, source_count, created_at
        FROM daily_briefings
        ORDER BY briefing_date DESC, created_at DESC
        LIMIT 1
        """
    ).fetchone()


def _briefing_content(rows: list[sqlite3.Row]) -> str:
    if not rows:
        return "No important academic updates are ready for briefing yet."

    lines = ["Daily Briefing"]
    for row in rows:
        category = row["category"]
        weight = BRIEFING_WEIGHTS.get(category, 0)
        title = row["subject"] or "Untitled email"
        detail = row["summary"] or row["reason"] or "Review this email."
        task_note = ""
        if row["task_count"]:
            task_note = f" ({row['task_count']} task(s), {row['tasks_saved']} new)"
        lines.append(
            f"- [{weight}] {category}: {title}{task_note} - {detail}"
        )
    return "\n".join(lines)


def cleanup_old_records(conn: sqlite3.Connection, retention_days: int) -> dict[str, int]:
    if retention_days < 0:
        raise ValueError("retention_days must be zero or greater")

    removed = {
        "tasks": _delete_older_than(conn, "tasks", retention_days),
        "email_summaries": _delete_older_than(conn, "email_summaries", retention_days),
        "daily_briefings": _delete_older_than(conn, "daily_briefings", retention_days),
        "reminders": _delete_older_than(conn, "reminders", retention_days),
        "sync_runs": _delete_older_than(conn, "sync_runs", retention_days),
        "debug_records": 0,
    }
    if _table_exists(conn, "debug_records"):
        removed["debug_records"] = _delete_older_than(
            conn, "debug_records", retention_days
        )
    conn.commit()
    logger.info(
        "Retention cleanup removed %s task record(s), %s summary record(s), "
        "%s briefing record(s), %s reminder record(s), %s sync run record(s), "
        "and %s debug record(s).",
        removed["tasks"],
        removed["email_summaries"],
        removed["daily_briefings"],
        removed["reminders"],
        removed["sync_runs"],
        removed["debug_records"],
    )
    return removed


def _delete_older_than(
    conn: sqlite3.Connection, table: str, retention_days: int
) -> int:
    cursor = conn.execute(
        f"""
        DELETE FROM {table}
        WHERE datetime(created_at) < datetime('now', ?)
        """,
        (f"-{retention_days} days",),
    )
    return cursor.rowcount


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table' AND name = ?
        """,
        (table,),
    ).fetchone()
    return row is not None


def _add_column_if_missing(
    conn: sqlite3.Connection, table: str, column: str, definition: str
) -> None:
    columns = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def save_tasks(conn: sqlite3.Connection, tasks: Iterable[ExtractedTask]) -> int:
    saved = 0
    for item in tasks:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO tasks (
                task,
                deadline,
                priority,
                category,
                priority_score,
                confidence,
                source_email_id,
                source_email_subject,
                source_email_sender,
                source_email_date
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item.task,
                item.deadline,
                item.priority,
                item.category,
                item.priority_score,
                item.confidence,
                item.source_email_id,
                item.source_email_subject,
                item.source_email_sender,
                item.source_email_date,
            ),
        )
        saved += cursor.rowcount
    conn.commit()
    return saved


def save_email_analysis(conn: sqlite3.Connection, analysis: EmailAnalysis) -> None:
    conn.execute(
        """
        INSERT INTO email_summaries (
            email_id,
            subject,
            sender,
            email_date,
            category,
            priority_score,
            confidence,
            summary,
            reason,
            raw_response,
            task_count,
            tasks_saved,
            duration_seconds
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(email_id) DO UPDATE SET
            subject = excluded.subject,
            sender = excluded.sender,
            email_date = excluded.email_date,
            category = excluded.category,
            priority_score = excluded.priority_score,
            confidence = excluded.confidence,
            summary = excluded.summary,
            reason = excluded.reason,
            raw_response = excluded.raw_response,
            task_count = excluded.task_count,
            tasks_saved = excluded.tasks_saved,
            duration_seconds = excluded.duration_seconds
        """,
        (
            analysis.email_id,
            analysis.subject,
            analysis.sender,
            analysis.email_date,
            analysis.category,
            analysis.priority_score,
            analysis.confidence,
            analysis.summary,
            analysis.reason,
            analysis.raw_response,
            len(analysis.tasks),
            analysis.tasks_saved,
            analysis.duration_seconds,
        ),
    )
    conn.commit()


def fetch_tasks(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            id,
            task,
            deadline,
            priority,
            category,
            priority_score,
            confidence,
            source_email_subject,
            source_email_sender,
            source_email_date,
            created_at
        FROM tasks
        ORDER BY
            priority_score DESC,
            NULLIF(deadline, '') IS NULL,
            deadline ASC,
            created_at DESC
        """
    ).fetchall()


def fetch_email_summaries(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            id,
            email_id,
            subject,
            sender,
            email_date,
            category,
            priority_score,
            confidence,
            summary,
            reason,
            raw_response,
            task_count,
            tasks_saved,
            duration_seconds,
            created_at
        FROM email_summaries
        ORDER BY
            priority_score DESC,
            confidence DESC,
            created_at DESC
        """
    ).fetchall()


def record_sync_run(
    conn: sqlite3.Connection,
    started_at: str,
    processed_count: int,
    tasks_created: int,
    failure_count: int,
    status: str,
) -> None:
    conn.execute(
        """
        INSERT INTO sync_runs (
            started_at,
            completed_at,
            processed_count,
            tasks_created,
            failure_count,
            status
        )
        VALUES (?, CURRENT_TIMESTAMP, ?, ?, ?, ?)
        """,
        (started_at, processed_count, tasks_created, failure_count, status),
    )
    conn.commit()


def dashboard_metrics(conn: sqlite3.Connection) -> dict[str, int]:
    emails_today = conn.execute(
        """
        SELECT COUNT(*)
        FROM email_summaries
        WHERE date(created_at) = date('now')
        """
    ).fetchone()[0]
    tasks_today = conn.execute(
        """
        SELECT COUNT(*)
        FROM tasks
        WHERE date(created_at) = date('now')
        """
    ).fetchone()[0]
    return {"emails_processed_today": emails_today, "tasks_created_today": tasks_today}


def upcoming_deadlines(conn: sqlite3.Connection, days: int = 7) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT task, deadline, priority_score, source_email_subject
        FROM tasks
        WHERE deadline != ''
          AND date(deadline) BETWEEN date('now') AND date('now', ?)
        ORDER BY date(deadline), priority_score DESC
        """,
        (f"+{days} days",),
    ).fetchall()
