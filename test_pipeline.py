from __future__ import annotations

import json
import sqlite3
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone

import requests

from database import (
    BRIEFING_WEIGHTS,
    cleanup_old_records,
    fetch_latest_briefing,
    fetch_email_summaries,
    fetch_tasks,
    generate_daily_briefing,
    get_last_successful_sync,
    init_db,
    save_email_analysis,
    save_tasks,
    set_last_successful_sync,
)
from gmail_client import fetch_unread_emails
from models import EmailAnalysis, EmailMessage, ExtractedTask
from notifications import NullNotificationProvider
from ollama_client import analyze_email, check_model_available, timeout_analysis
from priority import priority_score
from reminders import generate_reminders
from scheduler_service import BackgroundSyncScheduler


class FakeResponse:
    def __init__(self, content: str) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"message": {"content": self.content}}


class FakeTagsResponse:
    def __init__(self, models: list[dict]) -> None:
        self.models = models

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"models": self.models}


class FakeGmailCall:
    def __init__(self, response: dict) -> None:
        self.response = response

    def execute(self) -> dict:
        return self.response


class FakeMessages:
    def __init__(self) -> None:
        self.list_kwargs = None

    def list(self, **kwargs):
        self.list_kwargs = kwargs
        return FakeGmailCall({"messages": [{"id": "old"}, {"id": "new"}]})

    def get(self, userId: str, id: str, format: str):
        internal_dates = {
            "old": "1717916400000",
            "new": "1718092800000",
        }
        return FakeGmailCall(
            {
                "id": id,
                "internalDate": internal_dates[id],
                "snippet": f"{id} snippet",
                "payload": {
                    "headers": [
                        {"name": "Subject", "value": f"{id} subject"},
                        {"name": "From", "value": "teacher@example.edu"},
                        {"name": "Date", "value": "Tue, 11 Jun 2024 10:00:00 +0000"},
                    ],
                    "body": {"data": ""},
                },
            }
        )


class FakeUsers:
    def __init__(self, messages: FakeMessages) -> None:
        self._messages = messages

    def messages(self) -> FakeMessages:
        return self._messages


class FakeGmailService:
    def __init__(self) -> None:
        self.messages_resource = FakeMessages()

    def users(self) -> FakeUsers:
        return FakeUsers(self.messages_resource)


class PipelineTest(unittest.TestCase):
    def test_email_analysis_and_storage_pipeline(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        init_db(conn)

        email = EmailMessage(
            id="email-1",
            subject="Physics assignment due Friday",
            sender="teacher@example.edu",
            date="2026-06-09T09:00:00+05:30",
            received_at="2026-06-09T03:30:00+00:00",
            snippet="Submit the lab report by Friday.",
            body="Please submit the physics lab report by 2026-06-12.",
        )
        raw_response = json.dumps(
            {
                "category": "Assignment",
                "confidence": 0.94,
                "summary": "Physics lab report submission is due soon.",
                "reason": "The email explicitly asks for a lab report submission.",
                "tasks": [
                    {
                        "task": "Submit the physics lab report",
                        "deadline": "2026-06-12",
                        "priority": "high",
                    }
                ],
            }
        )

        with patch("ollama_client.requests.post", return_value=FakeResponse(raw_response)):
            analysis = analyze_email(email, "http://localhost:11434", "llama3.2:1b")

        save_email_analysis(conn, analysis)
        saved = save_tasks(conn, analysis.tasks)

        self.assertEqual(saved, 1)
        self.assertEqual(analysis.category, "Assignment")
        self.assertEqual(analysis.priority_score, 95)
        self.assertEqual(analysis.confidence, 0.94)
        self.assertEqual(analysis.raw_response, raw_response)
        self.assertGreaterEqual(analysis.duration_seconds, 0)

        tasks = fetch_tasks(conn)
        summaries = fetch_email_summaries(conn)

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["task"], "Submit the physics lab report")
        self.assertEqual(tasks[0]["category"], "Assignment")
        self.assertEqual(tasks[0]["priority_score"], 95)
        self.assertEqual(tasks[0]["confidence"], 0.94)
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0]["summary"], "Physics lab report submission is due soon.")
        self.assertGreaterEqual(summaries[0]["duration_seconds"], 0)
        conn.close()

    def test_low_ram_prompt_limits_body_size(self) -> None:
        email = EmailMessage(
            id="email-2",
            subject="Long notice",
            sender="office@example.edu",
            date="2026-06-10T09:00:00+05:30",
            received_at="2026-06-10T03:30:00+00:00",
            snippet="Important notice",
            body="A" * 5000,
        )
        raw_response = json.dumps(
            {
                "category": "Informational",
                "confidence": 0.8,
                "summary": "A notice was shared.",
                "reason": "No explicit action was present.",
                "tasks": [],
            }
        )

        with patch("ollama_client.requests.post", return_value=FakeResponse(raw_response)) as post:
            analyze_email(
                email,
                "http://localhost:11434",
                "llama3.2:1b",
                timeout=600,
                body_limit=1000,
                low_ram_mode=True,
            )

        sent_prompt = post.call_args.kwargs["json"]["messages"][1]["content"]
        self.assertIn("A" * 1000, sent_prompt)
        self.assertNotIn("A" * 1001, sent_prompt)
        self.assertEqual(post.call_args.kwargs["timeout"], 600)

    def test_timeout_analysis_can_be_persisted(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        init_db(conn)
        email = EmailMessage(
            id="email-3",
            subject="Slow email",
            sender="teacher@example.edu",
            date="2026-06-10T09:00:00+05:30",
            received_at="2026-06-10T03:30:00+00:00",
            snippet="",
            body="",
        )

        analysis = timeout_analysis(email, duration_seconds=600.0)
        save_email_analysis(conn, analysis)
        summaries = fetch_email_summaries(conn)

        self.assertEqual(summaries[0]["category"], "Timeout")
        self.assertEqual(summaries[0]["confidence"], 0)
        self.assertEqual(summaries[0]["task_count"], 0)
        self.assertEqual(summaries[0]["tasks_saved"], 0)
        self.assertEqual(
            summaries[0]["reason"], "Ollama request exceeded timeout limit"
        )
        conn.close()

    def test_model_health_check_finds_short_or_full_model_name(self) -> None:
        with patch(
            "ollama_client.requests.get",
            return_value=FakeTagsResponse([{"name": "llama3.2:1b"}]),
        ):
            ok, message = check_model_available("http://localhost:11434", "llama3.2:1b")

        self.assertTrue(ok)
        self.assertEqual(message, "Model found")

    def test_model_health_check_reports_unreachable_ollama(self) -> None:
        with patch(
            "ollama_client.requests.get",
            side_effect=requests.exceptions.ConnectionError("refused"),
        ):
            ok, message = check_model_available("http://localhost:11434", "llama3.2:1b")

        self.assertFalse(ok)
        self.assertIn("Ollama is not reachable", message)

    def test_cleanup_removes_only_records_older_than_retention(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        init_db(conn)
        conn.execute(
            """
            CREATE TABLE debug_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            INSERT INTO tasks (
                task,
                deadline,
                priority,
                category,
                confidence,
                source_email_id,
                created_at
            )
            VALUES
                ('Old task', '', 'low', 'Informational', 0.5, 'old-task', datetime('now', '-91 days')),
                ('Fresh task', '', 'low', 'Informational', 0.5, 'fresh-task', datetime('now', '-89 days'))
            """
        )
        conn.execute(
            """
            INSERT INTO email_summaries (
                email_id,
                category,
                confidence,
                created_at
            )
            VALUES
                ('old-summary', 'Informational', 0.5, datetime('now', '-91 days')),
                ('fresh-summary', 'Informational', 0.5, datetime('now', '-89 days'))
            """
        )
        conn.execute(
            """
            INSERT INTO debug_records (message, created_at)
            VALUES
                ('old debug', datetime('now', '-91 days')),
                ('fresh debug', datetime('now', '-89 days'))
            """
        )
        conn.commit()

        removed = cleanup_old_records(conn, retention_days=90)

        self.assertEqual(removed["tasks"], 1)
        self.assertEqual(removed["email_summaries"], 1)
        self.assertEqual(removed["debug_records"], 1)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
            1,
        )
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM email_summaries").fetchone()[0],
            1,
        )
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM debug_records").fetchone()[0],
            1,
        )
        self.assertEqual(
            conn.execute("SELECT task FROM tasks").fetchone()[0],
            "Fresh task",
        )
        conn.close()

    def test_sync_state_round_trips_last_successful_sync(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        init_db(conn)

        self.assertIsNone(get_last_successful_sync(conn))
        set_last_successful_sync(conn, "2026-06-10T12:00:00+00:00")

        self.assertEqual(
            get_last_successful_sync(conn),
            "2026-06-10T12:00:00+00:00",
        )
        conn.close()

    def test_daily_briefing_ranks_by_category_weight(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        init_db(conn)
        self.assertEqual(BRIEFING_WEIGHTS["Exam"], 100)
        conn.execute(
            """
            INSERT INTO email_summaries (
                email_id,
                subject,
                category,
                confidence,
                summary
            )
            VALUES
                ('info-1', 'Club newsletter', 'Informational', 0.99, 'General update.'),
                ('exam-1', 'Midterm schedule', 'Exam', 0.70, 'Exam schedule published.')
            """
        )
        conn.commit()

        briefing = generate_daily_briefing(conn)
        latest = fetch_latest_briefing(conn)

        self.assertEqual(briefing["id"], latest["id"])
        self.assertIn("[100] Exam: Midterm schedule", briefing["content"])
        self.assertLess(
            briefing["content"].find("[100] Exam"),
            briefing["content"].find("[30] Informational"),
        )
        conn.close()

    def test_priority_scoring_values(self) -> None:
        self.assertEqual(priority_score("Exam"), 100)
        self.assertEqual(priority_score("Assignment"), 95)
        self.assertEqual(priority_score("Urgent"), 90)
        self.assertEqual(priority_score("Fee/Administrative"), 80)
        self.assertEqual(priority_score("Opportunity"), 60)
        self.assertEqual(priority_score("Informational"), 30)
        self.assertEqual(priority_score("Ignore"), 0)

    def test_reminder_generation_and_duplicate_suppression(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        init_db(conn)
        deadline = (datetime.now(timezone.utc) + timedelta(days=3)).date().isoformat()
        task = ExtractedTask(
            task="Study for chemistry exam",
            deadline=deadline,
            priority="high",
            category="Exam",
            priority_score=100,
            confidence=0.9,
            source_email_id="exam-email",
            source_email_subject="Chemistry exam",
            source_email_sender="teacher@example.edu",
            source_email_date="2026-06-10T09:00:00+05:30",
        )
        analysis = EmailAnalysis(
            email_id="exam-email",
            subject="Chemistry exam",
            sender="teacher@example.edu",
            email_date="2026-06-10T09:00:00+05:30",
            category="Exam",
            priority_score=100,
            confidence=0.9,
            summary="Chemistry exam is coming up.",
            reason="Exam within seven days.",
            raw_response="{}",
            duration_seconds=0.1,
            tasks=[task],
        )

        created_once = generate_reminders(conn, analysis, NullNotificationProvider())
        created_twice = generate_reminders(conn, analysis, NullNotificationProvider())

        self.assertEqual(created_once, 1)
        self.assertEqual(created_twice, 0)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM reminders").fetchone()[0],
            1,
        )
        conn.close()

    def test_reminder_generation_skips_low_scores(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        init_db(conn)
        deadline = (datetime.now(timezone.utc) + timedelta(days=3)).date().isoformat()
        task = ExtractedTask(
            task="Read newsletter",
            deadline=deadline,
            priority="low",
            category="Informational",
            priority_score=30,
            confidence=0.9,
            source_email_id="info-email",
            source_email_subject="Newsletter",
            source_email_sender="office@example.edu",
            source_email_date="2026-06-10T09:00:00+05:30",
        )
        analysis = EmailAnalysis(
            email_id="info-email",
            subject="Newsletter",
            sender="office@example.edu",
            email_date="2026-06-10T09:00:00+05:30",
            category="Informational",
            priority_score=30,
            confidence=0.9,
            summary="General update.",
            reason="Low-priority informational email.",
            raw_response="{}",
            duration_seconds=0.1,
            tasks=[task],
        )

        created = generate_reminders(conn, analysis, NullNotificationProvider())

        self.assertEqual(created, 0)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM reminders").fetchone()[0],
            0,
        )
        conn.close()

    def test_background_scheduler_schedules_timer(self) -> None:
        timer_instances = []

        class FakeTimer:
            def __init__(self, interval, callback):
                self.interval = interval
                self.callback = callback
                self.daemon = False
                self.started = False
                self.cancelled = False
                timer_instances.append(self)

            def start(self):
                self.started = True

            def cancel(self):
                self.cancelled = True

        with patch("scheduler_service.threading.Timer", FakeTimer):
            scheduler = BackgroundSyncScheduler(interval_minutes=60)
            scheduler.start()
            scheduler.stop()

        self.assertEqual(timer_instances[0].interval, 3600)
        self.assertTrue(timer_instances[0].daemon)
        self.assertTrue(timer_instances[0].started)
        self.assertTrue(timer_instances[0].cancelled)

    def test_fetch_unread_emails_uses_last_sync_and_batch_limit(self) -> None:
        service = FakeGmailService()

        emails = fetch_unread_emails(
            service,
            max_results=5,
            newer_than="2024-06-10T00:00:00+00:00",
        )

        self.assertEqual(len(emails), 1)
        self.assertEqual(emails[0].id, "new")
        self.assertEqual(service.messages_resource.list_kwargs["maxResults"], 5)
        self.assertIn("is:unread", service.messages_resource.list_kwargs["q"])
        self.assertIn("after:2024/06/10", service.messages_resource.list_kwargs["q"])


if __name__ == "__main__":
    unittest.main()
