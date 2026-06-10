from __future__ import annotations

import time
from datetime import datetime, timezone

import streamlit as st

import config
from assistant_service import SYNC_BATCH_SIZE, run_sync_cycle
from database import (
    cleanup_old_records,
    connect,
    dashboard_metrics,
    fetch_email_summaries,
    fetch_latest_briefing,
    fetch_tasks,
    generate_daily_briefing,
    get_app_state,
    get_last_successful_sync,
    init_db,
    set_last_successful_sync,
    set_app_state,
    upcoming_deadlines,
)
from ollama_client import check_model_available
from scheduler_service import get_scheduler


st.set_page_config(page_title="Student Chief of Staff", page_icon=":books:", layout="wide")


def main() -> None:
    st.title("Student Chief of Staff")
    st.caption("Unread Gmail to classified academic signals, tasks, and summaries.")

    conn = connect(config.DATABASE_PATH)
    init_db(conn)
    cleanup_result = run_cleanup(conn)
    generate_daily_briefing(conn)
    start_background_scheduler(conn)
    diagnostics = get_startup_diagnostics(conn, cleanup_result)

    with st.sidebar:
        st.header("Sync")
        max_emails = st.number_input(
            "Unread emails to scan", min_value=1, max_value=SYNC_BATCH_SIZE, value=SYNC_BATCH_SIZE
        )
        mark_read = st.checkbox("Mark processed emails as read", value=True)
        show_debug = st.checkbox("Show debug output", value=True)
        low_ram_mode = st.checkbox("Low RAM mode", value=True)
        process = st.button("Fetch unread email", type="primary", use_container_width=True)
        st.divider()
        st.write(f"Ollama model: `{config.OLLAMA_MODEL}`")
        st.write(f"Timeout: `{config.OLLAMA_TIMEOUT}s`")
        st.write(f"Retention: `{config.RETENTION_DAYS} days`")
        st.write(f"Database: `{config.DATABASE_PATH.name}`")

    render_startup_diagnostics(diagnostics)

    if process:
        process_unread(
            max_emails=int(max_emails),
            mark_read=mark_read,
            show_debug=show_debug,
            low_ram_mode=low_ram_mode,
            conn=conn,
        )

    render_dashboard(conn)


def process_unread(
    max_emails: int,
    mark_read: bool,
    show_debug: bool,
    low_ram_mode: bool,
    conn,
) -> None:
    result = run_sync_cycle(
        conn,
        mark_read=mark_read,
        low_ram_mode=low_ram_mode,
        max_emails=max_emails,
    )
    log_cleanup(result.cleanup_result)
    if result.failures:
        st.warning(
            f"Processed {result.processed} email(s), saved {result.tasks_saved} "
            f"new task(s), and logged {result.failures} failure(s)."
        )
    else:
        st.success(
            f"Processed {result.processed} email(s), saved {result.tasks_saved} "
            "new task(s), and updated the daily briefing."
        )
    render_processing_debug(result.logs, [], show_debug)


def render_dashboard(conn) -> None:
    briefing = fetch_latest_briefing(conn)
    rows = fetch_tasks(conn)
    summaries = fetch_email_summaries(conn)

    render_daily_briefing(briefing)
    render_assistant_status(conn)
    st.subheader("Dashboard")
    task_tab, inbox_tab, debug_tab = st.tabs(["Tasks", "Inbox summaries", "Debug"])

    with task_tab:
        if not rows:
            st.info("No tasks yet. Fetch unread email to build your dashboard.")
        else:
            for category in _categories():
                category_rows = [row for row in rows if row["category"] == category]
                if not category_rows:
                    continue
                with st.expander(f"{category} tasks ({len(category_rows)})", expanded=category in {"Urgent", "Assignment", "Exam"}):
                    st.dataframe(
                        [
                            {
                                "task": row["task"],
                                "deadline": row["deadline"],
                                "priority": row["priority"],
                                "score": row["priority_score"],
                                "confidence": f"{row['confidence']:.2f}",
                                "source email": row["source_email_subject"],
                                "from": row["source_email_sender"],
                                "email date": row["source_email_date"],
                            }
                            for row in category_rows
                        ],
                        use_container_width=True,
                        hide_index=True,
                    )

    with inbox_tab:
        important = [
            row
            for row in summaries
            if row["category"] not in {"Ignore"} and row["task_count"] == 0
        ]
        if not important:
            st.info("No task-free important emails have been summarized yet.")
        else:
            for category in _categories():
                category_rows = [row for row in important if row["category"] == category]
                if not category_rows:
                    continue
                with st.expander(f"{category} summaries ({len(category_rows)})", expanded=category in {"Urgent", "Informational"}):
                    st.dataframe(
                        [
                            {
                                "summary": row["summary"],
                                "confidence": f"{row['confidence']:.2f}",
                                "source email": row["subject"],
                                "from": row["sender"],
                                "email date": row["email_date"],
                                "reason": row["reason"],
                            }
                            for row in category_rows
                        ],
                        use_container_width=True,
                        hide_index=True,
                    )

    with debug_tab:
        if not summaries:
            st.info("No processed email debug records yet.")
        else:
            st.dataframe(
                [
                    {
                        "source email": row["subject"],
                        "category": row["category"],
                        "score": row["priority_score"],
                        "confidence": f"{row['confidence']:.2f}",
                        "duration": f"{row['duration_seconds']:.2f}s",
                        "tasks found": row["task_count"],
                        "tasks saved": row["tasks_saved"],
                        "failure reason": row["reason"] if row["category"] in {"Timeout", "Processing failed"} else "",
                        "reason": row["reason"],
                    }
                    for row in summaries
                ],
                use_container_width=True,
                hide_index=True,
            )
            for row in summaries:
                with st.expander(f"Raw LLM response: {row['subject'] or '(no subject)'}"):
                    st.code(row["raw_response"] or "", language="json")


def render_processing_debug(logs: list[dict], analyses: list, show_debug: bool) -> None:
    if not show_debug:
        return
    st.subheader("Processing Debug")
    if logs:
        st.dataframe(logs, use_container_width=True, hide_index=True)
    for analysis in analyses:
        with st.expander(f"Raw LLM response: {analysis.subject or '(no subject)'}"):
            st.code(analysis.raw_response, language="json")


def render_daily_briefing(briefing) -> None:
    st.subheader("Daily Briefing")
    if not briefing:
        st.info("No briefing has been generated yet.")
        return
    st.caption(
        f"{briefing['briefing_date']} | "
        f"{briefing['source_count']} source email(s)"
    )
    st.markdown(briefing["content"])


def render_assistant_status(conn) -> None:
    metrics = dashboard_metrics(conn)
    deadlines = upcoming_deadlines(conn)
    cols = st.columns(4)
    cols[0].metric("Last sync", get_last_successful_sync(conn) or "Never")
    cols[1].metric("Next sync", get_app_state(conn, "next_scheduled_sync") or "Pending")
    cols[2].metric("Emails today", metrics["emails_processed_today"])
    cols[3].metric("Tasks today", metrics["tasks_created_today"])
    with st.expander("Upcoming deadlines", expanded=True):
        if not deadlines:
            st.info("No deadlines in the next 7 days.")
        else:
            st.dataframe(
                [
                    {
                        "task": row["task"],
                        "deadline": row["deadline"],
                        "score": row["priority_score"],
                        "source email": row["source_email_subject"],
                    }
                    for row in deadlines
                ],
                use_container_width=True,
                hide_index=True,
            )


def get_startup_diagnostics(conn, cleanup_result: dict[str, int]) -> dict:
    model_ok, model_message = check_model_available(config.OLLAMA_BASE_URL, config.OLLAMA_MODEL)
    return {
        "ollama_reachable": "Yes" if not model_message.startswith("Ollama is not reachable") else "No",
        "model_found": "Yes" if model_ok else "No",
        "model_name": config.OLLAMA_MODEL,
        "timeout": f"{config.OLLAMA_TIMEOUT}s",
        "retention_days": config.RETENTION_DAYS,
        "last_cleanup_removed": sum(cleanup_result.values()),
        "cleanup_result": cleanup_result,
        "last_successful_sync": get_last_successful_sync(conn) or "Never",
        "next_scheduled_sync": get_app_state(conn, "next_scheduled_sync") or "Pending",
        "database_status": _database_status(conn),
        "gmail_token_status": "Found" if config.GMAIL_TOKEN_PATH.exists() else "Missing",
        "message": model_message,
    }


def render_startup_diagnostics(diagnostics: dict) -> None:
    with st.expander("Startup diagnostics", expanded=True):
        cols = st.columns(3)
        cols[0].metric("Ollama reachable", diagnostics["ollama_reachable"])
        cols[1].metric("Model found", diagnostics["model_found"])
        cols[2].metric("Timeout", diagnostics["timeout"])
        st.write(f"Current model: `{diagnostics['model_name']}`")
        st.write(f"Retention period: {diagnostics['retention_days']} days")
        st.write(f"Last successful sync: {diagnostics['last_successful_sync']}")
        st.write(f"Next scheduled sync: {diagnostics['next_scheduled_sync']}")
        st.write(
            "Records removed during last cleanup: "
            f"{diagnostics['last_cleanup_removed']}"
        )
        st.write(f"Database status: {diagnostics['database_status']}")
        st.write(f"Gmail token status: {diagnostics['gmail_token_status']}")
        if diagnostics["model_found"] == "No":
            st.warning(diagnostics["message"])


def _database_status(conn) -> str:
    try:
        conn.execute("SELECT 1").fetchone()
    except Exception as exc:
        return f"Error: {exc}"
    return "Ready"


def run_cleanup(conn) -> dict[str, int]:
    return cleanup_old_records(conn, config.RETENTION_DAYS)


def log_cleanup(cleanup_result: dict[str, int]) -> None:
    st.write(
        "Cleanup removed "
        f"{cleanup_result['tasks']} task record(s), "
        f"{cleanup_result['email_summaries']} summary record(s), "
        f"{cleanup_result['daily_briefings']} briefing record(s), "
        f"{cleanup_result['reminders']} reminder record(s), "
        f"{cleanup_result['sync_runs']} sync run record(s), and "
        f"{cleanup_result['debug_records']} debug record(s)."
    )


def _failure_log(subject: str, analysis, tasks_found: int, tasks_saved: int) -> dict:
    return {
        "email": subject or "(no subject)",
        "category": analysis.category,
        "confidence": f"{analysis.confidence:.2f}",
        "duration": f"{analysis.duration_seconds:.2f}s",
        "tasks found": tasks_found,
        "tasks saved": tasks_saved,
        "failure reason": analysis.reason,
        "reason": analysis.reason,
    }


def start_background_scheduler(conn) -> None:
    scheduler = get_scheduler()
    scheduler.start()
    if scheduler.next_run_at:
        set_app_state(conn, "next_scheduled_sync", scheduler.next_run_at.isoformat())


def _categories() -> list[str]:
    return [
        "Urgent",
        "Assignment",
        "Exam",
        "Fee/Administrative",
        "Opportunity",
        "Informational",
        "Ignore",
    ]


if __name__ == "__main__":
    main()
