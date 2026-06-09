# Student Chief of Staff

Student Chief of Staff is a local Streamlit app that connects to Gmail with OAuth, fetches unread email, asks Ollama to extract assignments, deadlines, and important tasks, stores the results in SQLite, and shows them in a dashboard.

## Features

- Gmail OAuth login using a local browser flow
- Fetches unread Gmail messages
- Uses local Ollama for extraction
- Stores tasks in SQLite
- Streamlit dashboard with task, deadline, source email, and priority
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
ollama pull llama3.1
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

## Run

```powershell
streamlit run app.py
```

The first run opens a browser window for Google OAuth consent and creates `token.json`. After that, use the dashboard button to fetch unread Gmail messages and extract tasks.

## Notes

- The app requests Gmail read/modify access so it can fetch unread messages and mark processed messages as read.
- Extracted task data stays local in SQLite.
- Ollama must be running before processing messages.
