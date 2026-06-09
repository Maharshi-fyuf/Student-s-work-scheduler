from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable

from models import ExtractedTask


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
    conn.commit()


def save_tasks(conn: sqlite3.Connection, tasks: Iterable[ExtractedTask]) -> int:
    saved = 0
    for item in tasks:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO tasks (
                task,
                deadline,
                priority,
                source_email_id,
                source_email_subject,
                source_email_sender,
                source_email_date
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item.task,
                item.deadline,
                item.priority,
                item.source_email_id,
                item.source_email_subject,
                item.source_email_sender,
                item.source_email_date,
            ),
        )
        saved += cursor.rowcount
    conn.commit()
    return saved


def fetch_tasks(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            id,
            task,
            deadline,
            priority,
            source_email_subject,
            source_email_sender,
            source_email_date,
            created_at
        FROM tasks
        ORDER BY
            CASE LOWER(priority)
                WHEN 'high' THEN 1
                WHEN 'medium' THEN 2
                WHEN 'low' THEN 3
                ELSE 4
            END,
            NULLIF(deadline, '') IS NULL,
            deadline ASC,
            created_at DESC
        """
    ).fetchall()
