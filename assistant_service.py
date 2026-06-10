from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone

import requests

import config
from database import (
    cleanup_old_records,
    generate_daily_briefing,
    get_last_successful_sync,
    get_processed_email_ids,
    save_email_analysis,
    save_tasks,
    set_last_successful_sync,
    record_sync_run,
)
from gmail_client import fetch_unread_emails, get_gmail_service, mark_as_read
from notifications import DesktopNotificationProvider, NotificationProvider
from ollama_client import analyze_email, check_model_available, failure_analysis, timeout_analysis
from reminders import generate_reminders


logger = logging.getLogger(__name__)

SYNC_BATCH_SIZE = 5


@dataclass(frozen=True)
class SyncResult:
    processed: int
    tasks_saved: int
    failures: int
    emails_seen: int
    last_sync: str | None
    next_sync: str | None
    logs: list[dict]
    cleanup_result: dict[str, int]


def run_sync_cycle(
    conn,
    *,
    mark_read: bool = True,
    low_ram_mode: bool = True,
    notification_provider: NotificationProvider | None = None,
    max_emails: int = SYNC_BATCH_SIZE,
) -> SyncResult:
    notification_provider = notification_provider or DesktopNotificationProvider()
    cleanup_result = cleanup_old_records(conn, config.RETENTION_DAYS)
    sync_started_at = datetime.now(timezone.utc).isoformat()
    last_sync = get_last_successful_sync(conn)
    logs: list[dict] = []
    total_saved = 0
    processed = 0
    failures = 0

    model_ok, model_message = check_model_available(config.OLLAMA_BASE_URL, config.OLLAMA_MODEL)
    if not model_ok:
        logger.error(model_message)
        record_sync_run(conn, sync_started_at, 0, 0, 1, "model_unavailable")
        return SyncResult(0, 0, 1, 0, last_sync, None, [{"failure reason": model_message}], cleanup_result)

    service = get_gmail_service(
        credentials_path=config.GMAIL_CREDENTIALS_PATH,
        token_path=config.GMAIL_TOKEN_PATH,
    )
    emails = fetch_unread_emails(
        service,
        max_results=min(max_emails, SYNC_BATCH_SIZE),
        newer_than=last_sync,
    )
    processed_ids = get_processed_email_ids(conn)
    emails = [email for email in emails if email.id not in processed_ids]

    if not emails:
        set_last_successful_sync(conn, sync_started_at)
        generate_daily_briefing(conn)
        record_sync_run(conn, sync_started_at, 0, 0, 0, "success")
        return SyncResult(0, 0, 0, 0, sync_started_at, None, logs, cleanup_result)

    for email in emails:
        started_at = time.perf_counter()
        try:
            analysis = analyze_email(
                email=email,
                base_url=config.OLLAMA_BASE_URL,
                model=config.OLLAMA_MODEL,
                timeout=config.OLLAMA_TIMEOUT,
                body_limit=1000 if low_ram_mode else 1500,
                low_ram_mode=low_ram_mode,
            )
            saved = save_tasks(conn, analysis.tasks)
            analysis = replace(analysis, tasks_saved=saved)
            save_email_analysis(conn, analysis)
            reminder_count = generate_reminders(conn, analysis, notification_provider)
            total_saved += saved
            processed += 1
            logs.append(_log_row(email.subject, analysis, len(analysis.tasks), saved, "", reminder_count))
            if mark_read:
                mark_as_read(service, email.id)
        except requests.exceptions.Timeout:
            failures += 1
            duration = time.perf_counter() - started_at
            analysis = timeout_analysis(email, duration)
            save_email_analysis(conn, analysis)
            logs.append(_log_row(email.subject, analysis, 0, 0, analysis.reason, 0))
            logger.exception("Ollama timeout while processing email %s", email.id)
        except Exception as exc:
            failures += 1
            duration = time.perf_counter() - started_at
            analysis = failure_analysis(email, "Processing failed", str(exc), "", duration)
            save_email_analysis(conn, analysis)
            logs.append(_log_row(email.subject, analysis, 0, 0, analysis.reason, 0))
            logger.exception("Failed to process email %s", email.id)

    set_last_successful_sync(conn, sync_started_at)
    generate_daily_briefing(conn)
    record_sync_run(
        conn,
        sync_started_at,
        processed,
        total_saved,
        failures,
        "success_with_failures" if failures else "success",
    )
    return SyncResult(
        processed=processed,
        tasks_saved=total_saved,
        failures=failures,
        emails_seen=len(emails),
        last_sync=sync_started_at,
        next_sync=None,
        logs=logs,
        cleanup_result=cleanup_result,
    )


def _log_row(subject: str, analysis, tasks_found: int, tasks_saved: int, failure: str, reminders: int) -> dict:
    return {
        "email": subject or "(no subject)",
        "category": analysis.category,
        "score": analysis.priority_score,
        "confidence": f"{analysis.confidence:.2f}",
        "duration": f"{analysis.duration_seconds:.2f}s",
        "tasks found": tasks_found,
        "tasks saved": tasks_saved,
        "reminders": reminders,
        "failure reason": failure,
        "reason": analysis.reason,
    }
