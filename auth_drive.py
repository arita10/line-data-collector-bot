"""One-time interactive OAuth2 authorization helper for Google Drive uploads.

Run this script once to authorize your personal Google account (@gmail.com)
so the pipeline can upload LINE rework images into My Drive without hitting
the Service Account storage quota limitation.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from app.config import get_settings
from app.google_service import DRIVE_OAUTH_SCOPES


def main() -> int:
    settings = get_settings()
    client_path = Path(settings.GOOGLE_OAUTH_CLIENT_FILE)
    token_path = Path(settings.GOOGLE_OAUTH_TOKEN_FILE)

    if not client_path.exists():
        print(f"[ERROR] OAuth client file not found: {client_path.resolve()}")
        print("Download your OAuth 2.0 Desktop App JSON from Google Cloud Console")
        print(f"and save it as: {client_path.resolve()}")
        return 1

    creds: Credentials | None = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), DRIVE_OAUTH_SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                str(client_path),
                DRIVE_OAUTH_SCOPES,
            )
            creds = flow.run_local_server(
                port=0,
                access_type="offline",
                prompt="consent",
            )

        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json(), encoding="utf-8")
        print(f"[OK] Saved OAuth token to: {token_path.resolve()}")

    # Verify folder access immediately
    drive = build("drive", "v3", credentials=creds, cache_discovery=False)
    folder_id = settings.GOOGLE_DRIVE_FOLDER_ID
    if folder_id and "your_" not in folder_id:
        meta = (
            drive.files()
            .get(fileId=folder_id, fields="id, name, mimeType", supportsAllDrives=True)
            .execute()
        )
        print(f"[OK] Verified Google Drive folder access: {meta.get('name')} ({meta.get('id')})")
    else:
        print("[WARN] GOOGLE_DRIVE_FOLDER_ID is not set in .env yet.")

    return 0


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    sys.exit(main())
