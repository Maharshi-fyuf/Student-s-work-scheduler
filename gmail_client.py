from __future__ import annotations

import base64
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from models import EmailMessage


SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


def get_gmail_service(credentials_path: Path, token_path: Path):
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not credentials_path.exists():
                raise FileNotFoundError(
                    f"Missing Gmail OAuth credentials file: {credentials_path}"
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
            creds = flow.run_local_server(port=0)
        token_path.write_text(creds.to_json(), encoding="utf-8")

    return build("gmail", "v1", credentials=creds)


def fetch_unread_emails(
    service, max_results: int = 10, newer_than: str | None = None
) -> list[EmailMessage]:
    query = "is:unread"
    if newer_than:
        query = f"{query} after:{_gmail_after_date(newer_than)}"
    response = (
        service.users()
        .messages()
        .list(userId="me", labelIds=["UNREAD"], q=query, maxResults=max_results)
        .execute()
    )
    messages = response.get("messages", [])
    emails = [get_email(service, message["id"]) for message in messages]
    if newer_than:
        emails = [email for email in emails if _is_newer(email.received_at, newer_than)]
    return emails[:max_results]


def mark_as_read(service, message_id: str) -> None:
    service.users().messages().modify(
        userId="me", id=message_id, body={"removeLabelIds": ["UNREAD"]}
    ).execute()


def get_email(service, message_id: str) -> EmailMessage:
    payload = (
        service.users()
        .messages()
        .get(userId="me", id=message_id, format="full")
        .execute()
    )
    headers = payload.get("payload", {}).get("headers", [])
    subject = _header(headers, "Subject")
    sender = _header(headers, "From")
    date = _normalize_date(_header(headers, "Date"))
    received_at = _internal_date(payload.get("internalDate"))
    body = _extract_body(payload.get("payload", {}))

    return EmailMessage(
        id=message_id,
        subject=subject,
        sender=sender,
        date=date,
        received_at=received_at,
        snippet=payload.get("snippet", ""),
        body=body,
    )


def _gmail_after_date(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return value[:10].replace("-", "/")
    return parsed.astimezone(timezone.utc).strftime("%Y/%m/%d")


def _is_newer(received_at: str, newer_than: str) -> bool:
    try:
        received = datetime.fromisoformat(received_at)
        cutoff = datetime.fromisoformat(newer_than)
    except ValueError:
        return True
    return received > cutoff


def _internal_date(value: str | None) -> str:
    if not value:
        return datetime.now(timezone.utc).isoformat()
    return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).isoformat()


def _header(headers: list[dict], name: str) -> str:
    for header in headers:
        if header.get("name", "").lower() == name.lower():
            return header.get("value", "")
    return ""


def _normalize_date(value: str) -> str:
    if not value:
        return ""
    try:
        return parsedate_to_datetime(value).isoformat()
    except (TypeError, ValueError):
        return value


def _extract_body(payload: dict) -> str:
    parts = payload.get("parts", [])
    if not parts:
        return _decode_part(payload)

    plain_text = []
    html_text = []
    stack = list(parts)

    while stack:
        part = stack.pop(0)
        stack.extend(part.get("parts", []))
        mime_type = part.get("mimeType", "")
        decoded = _decode_part(part)
        if not decoded:
            continue
        if mime_type == "text/plain":
            plain_text.append(decoded)
        elif mime_type == "text/html":
            html_text.append(decoded)

    return "\n".join(plain_text or html_text)


def _decode_part(part: dict) -> str:
    data = part.get("body", {}).get("data")
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("utf-8")).decode(
        "utf-8", errors="replace"
    )
