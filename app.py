from __future__ import annotations

import streamlit as st

import config
from database import connect, fetch_tasks, init_db, save_tasks
from gmail_client import fetch_unread_emails, get_gmail_service, mark_as_read
from ollama_client import extract_tasks


st.set_page_config(page_title="Student Chief of Staff", page_icon=":books:", layout="wide")


def main() -> None:
    st.title("Student Chief of Staff")
    st.caption("Unread Gmail to assignments, deadlines, and important tasks.")

    conn = connect(config.DATABASE_PATH)
    init_db(conn)

    with st.sidebar:
        st.header("Sync")
        max_emails = st.number_input("Unread emails to scan", min_value=1, max_value=50, value=10)
        mark_read = st.checkbox("Mark processed emails as read", value=True)
        process = st.button("Fetch unread email", type="primary", use_container_width=True)
        st.divider()
        st.write(f"Ollama model: `{config.OLLAMA_MODEL}`")
        st.write(f"Database: `{config.DATABASE_PATH.name}`")

    if process:
        process_unread(max_emails=int(max_emails), mark_read=mark_read, conn=conn)

    render_dashboard(conn)


def process_unread(max_emails: int, mark_read: bool, conn) -> None:
    try:
        service = get_gmail_service(
            credentials_path=config.GMAIL_CREDENTIALS_PATH,
            token_path=config.GMAIL_TOKEN_PATH,
        )
        emails = fetch_unread_emails(service, max_results=max_emails)
    except Exception as exc:
        st.error(f"Could not connect to Gmail: {exc}")
        return

    if not emails:
        st.info("No unread emails found.")
        return

    progress = st.progress(0)
    total_saved = 0
    processed = 0

    for index, email in enumerate(emails, start=1):
        with st.status(f"Reading: {email.subject or '(no subject)'}", expanded=False):
            try:
                tasks = extract_tasks(
                    email=email,
                    base_url=config.OLLAMA_BASE_URL,
                    model=config.OLLAMA_MODEL,
                )
                saved = save_tasks(conn, tasks)
                total_saved += saved
                processed += 1
                if mark_read:
                    mark_as_read(service, email.id)
                st.write(f"Found {len(tasks)} task(s), saved {saved} new task(s).")
            except Exception as exc:
                st.warning(f"Skipped this email: {exc}")
        progress.progress(index / len(emails))

    st.success(f"Processed {processed} email(s) and saved {total_saved} new task(s).")


def render_dashboard(conn) -> None:
    rows = fetch_tasks(conn)

    st.subheader("Task Dashboard")
    if not rows:
        st.info("No tasks yet. Fetch unread email to build your dashboard.")
        return

    data = [
        {
            "task": row["task"],
            "deadline": row["deadline"],
            "source email": row["source_email_subject"],
            "priority": row["priority"],
            "from": row["source_email_sender"],
            "email date": row["source_email_date"],
        }
        for row in rows
    ]
    st.dataframe(data, use_container_width=True, hide_index=True)


if __name__ == "__main__":
    main()
