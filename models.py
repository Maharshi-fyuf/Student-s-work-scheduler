from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


EmailCategory = Literal[
    "Urgent",
    "Assignment",
    "Exam",
    "Fee/Administrative",
    "Opportunity",
    "Informational",
    "Ignore",
]


@dataclass(frozen=True)
class EmailMessage:
    id: str
    subject: str
    sender: str
    date: str
    received_at: str
    snippet: str
    body: str


@dataclass(frozen=True)
class ExtractedTask:
    task: str
    deadline: str
    priority: str
    category: str
    priority_score: int
    confidence: float
    source_email_id: str
    source_email_subject: str
    source_email_sender: str
    source_email_date: str


@dataclass(frozen=True)
class EmailAnalysis:
    email_id: str
    subject: str
    sender: str
    email_date: str
    category: str
    priority_score: int
    confidence: float
    summary: str
    reason: str
    raw_response: str
    duration_seconds: float
    tasks: list[ExtractedTask]
    tasks_saved: int = 0
