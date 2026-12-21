# Student Chief of Staff

Student Chief of Staff is a local autonomous assistant that connects to Gmail with OAuth, checks for new unread email while the dashboard is running, asks local Ollama to classify academic email, extracts tasks and deadlines, generates reminders, stores results in SQLite, and shows a Streamlit dashboard.

## Features

- Gmail OAuth login using a local browser flow
- Fetches unread Gmail messages
- Uses local Ollama for extraction
- Stores tasks in SQLite
- Classifies email as Urgent, Assignment, Exam, Fee/Administrative, Opportunity, Informational, or Ignore
- Stores confidence scores, classification reasons, summaries, and raw LLM responses
- Streamlit dashboard with category-specific task and inbox summary views
- Startup diagnostics for Ollama, model availability, Gmail token, timeout, and database status
- Low RAM mode for smaller prompts on 4GB machines
- Automatic retention cleanup for old tasks, summaries, briefings, reminders, sync runs, and debug records
- Incremental sync that fetches only unread email newer than the last successful sync
- Daily briefing generated from weighted email categories
- Hourly sync inside the running Streamlit process
- Reminder engine for high-priority tasks due within 7 days
- Windows desktop popups; notifications are logged on other platforms
- Marks processed messages as read by default

## Setup

1. Create and activate a virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

2. Install dependencies:

```powershell
pip install -r requirements.txt
```

3. Install and start Ollama:

```powershell
ollama pull llama3.2:1b
ollama serve
```

4. Create a Google OAuth client:

- Go to the Google Cloud Console.
- Create or select a project.
- Enable the Gmail API.
- Configure the OAuth consent screen.
- Create OAuth credentials for a Desktop application.
- Download the JSON file and save it as `credentials.json` in this project folder.

5. Optional: copy environment defaults:

```powershell
Copy-Item .env.example .env
```

Edit `.env` if you want a different Ollama model, Ollama URL, database path, or Gmail credential path.

Useful `.env` options:

```powershell
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=llama3.2:1b
OLLAMA_TIMEOUT=600
RETENTION_DAYS=90
DATABASE_PATH=student_chief_of_staff.db
GMAIL_TOKEN_PATH=token.json
GMAIL_CREDENTIALS_PATH=credentials.json
```

## Run

```powershell
streamlit run app.py
```

Open the dashboard using the URL printed by Streamlit. The first sync that needs Gmail credentials opens a browser window for OAuth consent and saves `token.json`. Use the dashboard button if you do not want to wait for the next scheduled sync.

The hourly timer starts inside the Streamlit process when the dashboard runs. It is not an independent background service and stops when the Streamlit process or computer stops. The default is to mark processed Gmail messages as read. The dashboard checkbox applies to a manual run; the hourly timer uses the default. To review the pipeline without signing in or changing an inbox, use the mocked test below instead.

## Architecture

- `app.py`: Streamlit dashboard, diagnostics, manual sync trigger, and scheduler startup.
- `assistant_service.py`: shared business flow for sync cycles. Both the scheduler and manual button call this service.
- `scheduler_service.py`: lightweight background scheduler using a daemon timer. It runs every 60 minutes.
- `gmail_client.py`: Gmail OAuth, incremental unread search, message fetch, and mark-as-read.
- `ollama_client.py`: compact low-RAM Ollama prompts and model health check.
- `database.py`: SQLite schema, retention cleanup, sync state, daily briefings, dashboard metrics, reminders, and priority sorting.
- `priority.py`: category-to-score mapping.
- `reminders.py`: reminder generation and duplicate suppression.
- `notifications.py`: notification interface plus desktop notification provider.

Sync runs are incremental:

- The app stores the last successful sync timestamp in SQLite.
- Each sync fetches only unread email newer than that timestamp.
- Each batch is capped at 5 emails to keep local Ollama processing predictable.
- Already processed email IDs are skipped, so restarts and reruns do not reprocess old email.
- Partial results are saved immediately after each email.
- Failures are logged and saved as debug records; the cycle continues with the next email.
- The sync timestamp advances after the cycle completes. Global failures such as missing Gmail/Ollama availability do not advance it.

Before processing, the app checks `OLLAMA_BASE_URL/api/tags` and verifies the selected model is installed. If Ollama is unreachable or the model is missing, processing stops immediately instead of waiting for slow request timeouts.

The app also runs retention cleanup at startup and before every email sync. By default, records older than 90 days are removed from `tasks`, `email_summaries`, `daily_briefings`, `reminders`, `sync_runs`, and `debug_records` when that table exists. Records newer than the configured retention period are not deleted.

To change the retention period, set `RETENTION_DAYS` in `.env`:

```powershell
RETENTION_DAYS=120
```

For a 4GB RAM laptop, keep `Low RAM mode` enabled in the sidebar. This mode:

- Sends only subject, sender, date, snippet, and the first 1000 characters of body text
- Uses a shorter prompt
- Keeps Ollama context smaller
- Processes and updates progress one email at a time

With Low RAM mode disabled, the app still keeps prompts compact by sending only the first 1500 characters of body text.

## Dashboard

The dashboard starts with a Daily Briefing and assistant status metrics, then shows three sections:

- Daily Briefing: a stored SQLite briefing generated from recent classified email. Items are ranked by category weight.
- Assistant status: last sync time, next scheduled sync, emails processed today, tasks created today, and upcoming deadlines.

- Tasks: explicit action items grouped by category. Each row shows the task, deadline, source email, priority, and confidence.
- Inbox summaries: important emails that do not contain explicit tasks. These are grouped by category and include the summary, source email, confidence, and classification reason.
- Debug: stored classification decisions and raw Ollama JSON responses for processed emails.

Briefing weights:

```text
Exam                    100
Assignment               95
Urgent                   90
Fee/Administrative       80
Opportunity              60
Informational            30
Spam                      0
```

`Ignore` is also treated as weight `0` and is excluded from the briefing.

The same scores are stored on task and email summary records, and dashboard queries sort by score first.

## Reminder Engine

Reminders are generated when both conditions are true:

- The email classification score is at least `90`.
- The task deadline is within the next 7 days.

Duplicate reminders are prevented with a unique key on source email, task, deadline, and notification channel.

## Notification Framework

Business logic depends on the `NotificationProvider` interface, not a specific channel. The current implementation includes:

- `DesktopNotificationProvider`: sends a desktop popup on Windows and logs on other platforms.
- `NullNotificationProvider`: useful for tests and future dry-run modes.

Telegram, WhatsApp, email, and mobile push can be added by implementing the same provider interface and passing it to the sync/reminder service.

The debug tables include email subject, category, confidence, processing duration, tasks found, tasks saved, and failure reason. Every processed email gets a debug record, including timeout and processing failures.

The Startup diagnostics panel shows the retention period and how many records were removed during the last cleanup.

Enable `Show debug output` in the sidebar to see:

- A processing log for each email
- Classification category
- Confidence score
- Processing duration
- Number of tasks found and saved
- Failure reason, if any
- Classification reason
- Raw Ollama JSON response

## Testing

Run the local pipeline test:

```powershell
python -m unittest test_pipeline.py
```

This test mocks Ollama responses, analyzes sample email, verifies compact low-RAM prompts, stores classification and task data in SQLite, verifies timeout debug records, checks model health-check behavior, confirms retention cleanup removes only records older than the configured period, verifies last-sync persistence, tests Gmail incremental filtering, checks Daily Briefing ranking, verifies reminder generation, checks duplicate reminder suppression, validates priority scoring, and tests scheduler behavior. It does not require Gmail credentials or a running Ollama server.

For a real end-to-end test:

1. Start Ollama with the configured model.
2. Run `streamlit run app.py`.
3. Leave `Show debug output` enabled.
4. Fetch unread email.
5. Review startup diagnostics before processing starts.
6. Review the processing log and raw LLM response for each email.
7. Confirm explicit tasks appear under `Tasks`.
8. Confirm important non-task emails appear under `Inbox summaries`.
9. Confirm timeout or processing failures appear under `Debug` instead of stopping the whole run.

## Test findings

- Local syntax validation should pass with `python -m py_compile app.py config.py database.py gmail_client.py models.py ollama_client.py priority.py reminders.py notifications.py assistant_service.py scheduler_service.py test_pipeline.py`.
- The mocked pipeline test verifies classification parsing, confidence handling, raw response capture, SQLite persistence, task retrieval, inbox summary retrieval, compact prompt sizing, timeout persistence, model health checks, and 90-day retention cleanup safety.
- Incremental sync tests verify newer-than-last-sync filtering and the 5-email batch limit.
- Daily Briefing tests verify category-weighted ranking and SQLite storage.
- Reminder tests verify score/deadline rules and duplicate suppression.
- Scheduler tests verify 60-minute background scheduling behavior.
- A live Gmail/Ollama test depends on local credentials, unread email, and a running Ollama server. Use the debug section to inspect any emails that classify as `Ignore` or produce zero tasks.

## Performance notes

- `OLLAMA_TIMEOUT` defaults to 600 seconds because local models on low-memory machines can be slow.
- Low RAM mode is recommended on 4GB RAM machines.
- If timeouts continue, use a smaller Ollama model, reduce unread emails per batch, and keep other memory-heavy applications closed.
- The app intentionally limits body text instead of sending full email bodies. This improves reliability but can miss tasks buried deep in very long emails.
- The background scheduler runs while the Streamlit process is alive. For always-on operation, run Streamlit from a startup task, scheduled task, or service wrapper.

## Notes

- The app requests Gmail read/modify access so it can fetch unread messages and mark processed messages as read.
- Extracted task data, summaries, reasons, confidence scores, and raw LLM responses stay local in SQLite.
- Ollama must be running before processing messages.
