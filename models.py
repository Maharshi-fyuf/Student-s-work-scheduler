from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EmailMessage:
    id: str
    subject: str
    sender: str
    date: str
    snippet: str
    body: str


@dataclass(frozen=True)
class ExtractedTask:
    task: str
    deadline: str
    priority: str
    source_email_id: str
    source_email_subject: str
    source_email_sender: str
    source_email_date: str
