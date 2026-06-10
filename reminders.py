from __future__ import annotations

from datetime import datetime, timedelta, timezone

from models import EmailAnalysis
from notifications import Notification, NotificationProvider


def generate_reminders(
    conn,
    analysis: EmailAnalysis,
    notification_provider: NotificationProvider,
) -> int:
    created = 0
    for task in analysis.tasks:
        if analysis.priority_score < 90:
            continue
        deadline = _parse_deadline(task.deadline)
        if deadline is None:
            continue
        now = datetime.now(timezone.utc)
        if not now <= deadline <= now + timedelta(days=7):
            continue
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO reminders (
                source_email_id,
                task,
                deadline,
                priority_score,
                notification_channel,
                status
            )
            VALUES (?, ?, ?, ?, 'desktop', 'pending')
            """,
            (analysis.email_id, task.task, task.deadline, analysis.priority_score),
        )
        if cursor.rowcount:
            created += 1
            sent = notification_provider.send(
                Notification(
                    title="Student Chief of Staff reminder",
                    message=f"{task.task} is due {task.deadline}",
                )
            )
            conn.execute(
                """
                UPDATE reminders
                SET status = ?, sent_at = CURRENT_TIMESTAMP
                WHERE source_email_id = ? AND task = ? AND deadline = ?
                """,
                ("sent" if sent else "pending", analysis.email_id, task.task, task.deadline),
            )
    conn.commit()
    return created


def _parse_deadline(value: str) -> datetime | None:
    if not value:
        return None
    raw = value.strip()
    if len(raw) == 10:
        candidates = [raw + "T23:59:59+00:00"]
    else:
        candidates = [raw]
    for candidate in candidates:
        try:
            parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return None
