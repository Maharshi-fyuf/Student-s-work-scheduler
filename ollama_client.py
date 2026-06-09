from __future__ import annotations

import json
from typing import Any

import requests

from models import EmailMessage, ExtractedTask


SYSTEM_PROMPT = """
You extract actionable school tasks from emails for a student.
Return only valid JSON in this shape:
{
  "tasks": [
    {
      "task": "short actionable task",
      "deadline": "YYYY-MM-DD, ISO datetime, or empty string if unknown",
      "priority": "high|medium|low"
    }
  ]
}
Rules:
- Include assignments, deadlines, exams, meetings, forms, payments, and urgent reminders.
- Do not invent deadlines.
- Use high for urgent or near-deadline items, medium for ordinary assigned work, low for FYI tasks.
- If no task exists, return {"tasks":[]}.
""".strip()


def extract_tasks(
    email: EmailMessage, base_url: str, model: str, timeout: int = 120
) -> list[ExtractedTask]:
    prompt = f"""
Subject: {email.subject}
From: {email.sender}
Date: {email.date}
Snippet: {email.snippet}

Email body:
{email.body[:12000]}
""".strip()

    response = requests.post(
        f"{base_url}/api/chat",
        json={
            "model": model,
            "stream": False,
            "format": "json",
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=timeout,
    )
    response.raise_for_status()
    content = response.json()["message"]["content"]
    payload = _safe_json(content)

    tasks = []
    for item in payload.get("tasks", []):
        task = str(item.get("task", "")).strip()
        if not task:
            continue
        priority = str(item.get("priority", "medium")).strip().lower()
        if priority not in {"high", "medium", "low"}:
            priority = "medium"
        tasks.append(
            ExtractedTask(
                task=task,
                deadline=str(item.get("deadline", "")).strip(),
                priority=priority,
                source_email_id=email.id,
                source_email_subject=email.subject,
                source_email_sender=email.sender,
                source_email_date=email.date,
            )
        )
    return tasks


def _safe_json(content: str) -> dict[str, Any]:
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        start = content.find("{")
        end = content.rfind("}")
        if start == -1 or end == -1:
            return {"tasks": []}
        return json.loads(content[start : end + 1])
