# LINE Data Collector Bot (Rework Pipeline)

Real-time FastAPI webhook pipeline that collects Rework reports and follow-up photos from LINE chats/groups into **Google Sheets** and **Google Drive**, ready for both local development and **Vercel Serverless** deployment.

## Features
- **Regex Rework Parser (`app/parser.py`)**: Extracts all 8 rework fields (`Issue at`, `Rotation`, `Wiring part`, `Serial No.SEWT`, `Model Ford`, `Issue + Connector Number`, `Responsibility`, `Date of edit`), supports Thai/English values, and ignores casual chat messages.
- **Bilingual Bot Messages (TH / EN)**: Automatic welcome message on friend add (`FollowEvent`) and group invite (`JoinEvent`), `help` / `template` / `รูปแบบ` command, and bilingual save/photo confirmations.
- **Photo-to-Row Correlation (`app/buffer.py` + Google Sheets fallback)**: Matches follow-up images within `BUFFER_TTL_SECONDS` (default 120s) per `(group_id, user_id)`, with automatic Google Sheets fallback so image matching still works across Vercel serverless cold starts.
- **Google Sheets + Google Drive (`app/google_service.py`)**: Supports Service Account (Sheets + Shared Drive) and OAuth2 user token (personal Gmail My Drive), loadable from either local files or environment variables (`GOOGLE_SERVICE_ACCOUNT_JSON`, `GOOGLE_OAUTH_TOKEN_JSON`).

## Project Structure
```text
.
├── api/
│   └── index.py          # Vercel Serverless ASGI entrypoint
├── app/
│   ├── __init__.py
│   ├── config.py         # Pydantic settings (.env / Vercel env vars)
│   ├── parser.py         # Regex rework message parser
│   ├── buffer.py         # In-memory TTL buffer
│   ├── line_service.py   # LINE Messaging API v3 wrapper
│   ├── google_service.py # Google Sheets & Drive integration
│   └── main.py           # FastAPI app & LINE webhook handlers
├── tests/
│   └── test_parser.py    # Offline unit tests
├── auth_drive.py         # One-time local OAuth2 login helper for Drive
├── vercel.json           # Vercel rewrite config
├── .env.example          # Environment variable template
└── requirements.txt
```

## Deploy to Vercel

1. Import this repository in [Vercel](https://vercel.com/new).
2. Add the following **Environment Variables** in Vercel Project Settings:

| Variable | Value |
| :--- | :--- |
| `APP_ENV` | `production` |
| `TIMEZONE` | `Asia/Bangkok` |
| `LINE_CHANNEL_SECRET` | LINE Messaging API Channel Secret |
| `LINE_CHANNEL_ACCESS_TOKEN` | LINE Messaging API Channel Access Token |
| `LINE_REPLY_ENABLED` | `true` |
| `GOOGLE_SPREADSHEET_ID` | Target Google Sheet ID |
| `GOOGLE_SHEET_NAME` | `Rework_Log` |
| `GOOGLE_DRIVE_FOLDER_ID` | Target Google Drive Folder ID |
| `GOOGLE_DRIVE_MAKE_PUBLIC` | `true` |
| `GOOGLE_DRIVE_AUTH_MODE` | `auto` |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Full JSON content of `credentials/service_account.json` |
| `GOOGLE_OAUTH_TOKEN_JSON` | Full JSON content of `credentials/drive_token.json` *(required for personal Gmail My Drive)* |
| `BUFFER_TTL_SECONDS` | `120` |

> **Important (Personal Gmail OAuth2):** Publish your Google Cloud OAuth Consent Screen from **Testing** to **In Production** so the refresh token does not expire every 7 days.

3. Deploy, then verify `https://<your-vercel-domain>/health` returns `{"status": "ok", "sync_webhook_processing": true, ...}`.
4. Set the **LINE Webhook URL** in LINE Developers Console to:
   ```text
   https://<your-vercel-domain>/webhook/line
   ```
   Click **Verify** and ensure **Use webhook** is enabled.

## Local Development & Tests
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m unittest discover -s tests -v
uvicorn app.main:app --host 127.0.0.1 --port 8080 --reload
```
