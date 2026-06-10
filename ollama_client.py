from __future__ import annotations

import json
import time
from typing import Any

import requests

from models import EmailAnalysis, EmailMessage, ExtractedTask
from priority import priority_score


CATEGORIES = {
    "Urgent",
    "Assignment",
    "Exam",
    "Fee/Administrative",
    "Opportunity",
    "Informational",
    "Ignore",
}


SYSTEM_PROMPT = """
You extract actionable school tasks from emails for a student.
Return only valid JSON in this shape:
{
  "category": "Urgent|Assignment|Exam|Fee/Administrative|Opportunity|Informational|Ignore",
  "confidence": 0.0,
  "summary": "one sentence summary of why this email matters, or empty string",
  "reason": "brief explanation of classification and task decision",
  "tasks": [
    {
      "task": "short actionable task",
      "deadline": "YYYY-MM-DD, ISO datetime, or empty string if unknown",
      "priority": "high|medium|low"
    }
  ]
}
Rules:
- Classify every email into exactly one category.
- Use Urgent for time-sensitive items requiring quick attention.
- Use Assignment for homework, submissions, project work, readings, or deliverables.
- Use Exam for tests, quizzes, practicals, exam schedules, admit cards, or results.
- Use Fee/Administrative for payments, forms, registration, documents, notices, attendance, or office processes.
- Use Opportunity for competitions, internships, workshops, scholarships, events, or hackathons.
- Use Informational for important academic updates that do not require an explicit action.
- Use Ignore for promotions, spam, newsletters, or irrelevant email.
- Include tasks for assignments, deadlines, exams, meetings, forms, payments, and urgent reminders.
- For important emails without explicit tasks, return a useful summary and an empty tasks array.
- Do not invent deadlines.
- Use high for urgent or near-deadline items, medium for ordinary assigned work, low for FYI tasks.
- Confidence must be a number from 0.0 to 1.0.
- If no task exists, return an empty tasks array.
""".strip()


def check_model_available(base_url: str, model: str, timeout: int = 10) -> tuple[bool, str]:
    try:
        response = requests.get(f"{base_url}/api/tags", timeout=timeout)
        response.raise_for_status()
    except requests.RequestException as exc:
        return False, f"Ollama is not reachable: {exc}"

    models = response.json().get("models", [])
    names = {item.get("name", "") for item in models}
    short_names = {name.split(":", 1)[0] for name in names}
    if model in names or model in short_names:
        return True, "Model found"
    return False, f"Model '{model}' was not found. Available models: {', '.join(sorted(names)) or 'none'}"


def analyze_email(
    email: EmailMessage,
    base_url: str,
    model: str,
    timeout: int = 600,
    body_limit: int = 1500,
    low_ram_mode: bool = False,
) -> EmailAnalysis:
    started_at = time.perf_counter()
    prompt = _build_prompt(email, body_limit=body_limit, low_ram_mode=low_ram_mode)

    response = requests.post(
        f"{base_url}/api/chat",
        json={
            "model": model,
            "stream": False,
            "format": "json",
            "messages": [
                {"role": "system", "content": _system_prompt(low_ram_mode)},
                {"role": "user", "content": prompt},
            ],
            "options": {
                "num_ctx": 2048 if low_ram_mode else 4096,
                "temperature": 0,
            },
        },
        timeout=timeout,
    )
    response.raise_for_status()
    content = response.json()["message"]["content"]
    duration = time.perf_counter() - started_at
    payload = _safe_json(content)
    category = _clean_category(payload.get("category"))
    score = priority_score(category)
    confidence = _clean_confidence(payload.get("confidence"))
    summary = str(payload.get("summary", "")).strip()
    reason = str(payload.get("reason", "")).strip()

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
                category=category,
                priority_score=score,
                confidence=confidence,
                source_email_id=email.id,
                source_email_subject=email.subject,
                source_email_sender=email.sender,
                source_email_date=email.date,
            )
        )
    return EmailAnalysis(
        email_id=email.id,
        subject=email.subject,
        sender=email.sender,
        email_date=email.date,
        category=category,
        priority_score=score,
        confidence=confidence,
        summary=summary,
        reason=reason,
        raw_response=content,
        duration_seconds=duration,
        tasks=tasks,
    )


def timeout_analysis(email: EmailMessage, duration_seconds: float) -> EmailAnalysis:
    return failure_analysis(
        email=email,
        category="Timeout",
        reason="Ollama request exceeded timeout limit",
        raw_response="",
        duration_seconds=duration_seconds,
    )


def failure_analysis(
    email: EmailMessage,
    category: str,
    reason: str,
    raw_response: str,
    duration_seconds: float,
) -> EmailAnalysis:
    return EmailAnalysis(
        email_id=email.id,
        subject=email.subject,
        sender=email.sender,
        email_date=email.date,
        category=category,
        priority_score=priority_score(category),
        confidence=0.0,
        summary="",
        reason=reason,
        raw_response=raw_response,
        duration_seconds=duration_seconds,
        tasks=[],
    )


def _build_prompt(email: EmailMessage, body_limit: int, low_ram_mode: bool) -> str:
    body = email.body[:body_limit]
    if low_ram_mode:
        return f"""
Classify this school email and extract only explicit tasks.
Subject: {email.subject}
From: {email.sender}
Date: {email.date}
Snippet: {email.snippet}
Body: {body}
""".strip()
    return f"""
Subject: {email.subject}
From: {email.sender}
Date: {email.date}
Snippet: {email.snippet}

Email body:
{body}
""".strip()


def _system_prompt(low_ram_mode: bool) -> str:
    if not low_ram_mode:
        return SYSTEM_PROMPT
    return (
        SYSTEM_PROMPT
        + "\nKeep the response minimal. Prefer one concise summary and at most three tasks."
    )


def _clean_category(value: Any) -> str:
    category = str(value or "Informational").strip()
    return category if category in CATEGORIES else "Informational"


def _clean_confidence(value: Any) -> float:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, confidence))


def _safe_json(content: str) -> dict[str, Any]:
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        start = content.find("{")
        end = content.rfind("}")
        if start == -1 or end == -1:
            return {"tasks": []}
        return json.loads(content[start : end + 1])
