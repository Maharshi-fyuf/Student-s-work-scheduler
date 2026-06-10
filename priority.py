from __future__ import annotations


PRIORITY_SCORES = {
    "Exam": 100,
    "Assignment": 95,
    "Urgent": 90,
    "Fee/Administrative": 80,
    "Opportunity": 60,
    "Informational": 30,
    "Spam": 0,
    "Ignore": 0,
    "Timeout": 0,
    "Processing failed": 0,
}


def priority_score(category: str) -> int:
    return PRIORITY_SCORES.get(category, 0)
