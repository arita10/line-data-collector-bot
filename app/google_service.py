"""Google Sheets and Google Drive integration service (Service Account + Drive OAuth2)."""

from __future__ import annotations

import io
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials as OAuthCredentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

from app.config import Settings
from app.parser import SHEET_HEADERS, ReworkRecord

logger = logging.getLogger(__name__)

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]
DRIVE_OAUTH_SCOPES = [
    "https://www.googleapis.com/auth/drive",
]

_ROW_RANGE_RE = re.compile(r"![A-Z]+(?P<row>\d+)(?::[A-Z]+\d+)?$")


@dataclass
class RecentSheetMatch:
    """Matched recent rework row retrieved from Google Sheets (serverless fallback)."""

    row_index: int
    serial_no_sewt: str
    wiring_part: str
    image_urls: List[str]


def _col_index_to_letter(col_index_1based: int) -> str:
    """Convert 1-based column index to A1 column letters (1 -> A, 27 -> AA)."""
    letters: List[str] = []
    idx = col_index_1based
    while idx > 0:
        idx, remainder = divmod(idx - 1, 26)
        letters.append(chr(ord("A") + remainder))
    return "".join(reversed(letters))


def _parse_sheet_timestamp(raw_ts: str, tz_name: str) -> Optional[datetime]:
    """Parse Google Sheets timestamp cell into timezone-aware datetime."""
    cleaned = raw_ts.strip()
    if not cleaned:
        return None
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = timezone.utc

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    return None


class GoogleService:
    """Handles Google Sheets row writes/updates and Google Drive image uploads."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._credentials: Optional[service_account.Credentials] = None
        self._drive_oauth_creds: Optional[OAuthCredentials] = None
        self._sheets_service: Any = None
        self._drive_service: Any = None
        self._header_verified = False

    def _get_credentials(self) -> service_account.Credentials:
        """Lazily load Google Service Account credentials."""
        if self._credentials is not None:
            return self._credentials

        if self._settings.GOOGLE_SERVICE_ACCOUNT_JSON:
            info = json.loads(self._settings.GOOGLE_SERVICE_ACCOUNT_JSON)
            self._credentials = service_account.Credentials.from_service_account_info(
                info,
                scopes=GOOGLE_SCOPES,
            )
        else:
            self._credentials = service_account.Credentials.from_service_account_file(
                self._settings.GOOGLE_SERVICE_ACCOUNT_FILE,
                scopes=GOOGLE_SCOPES,
            )
        return self._credentials

    def _should_use_oauth_for_drive(self) -> bool:
        mode = self._settings.GOOGLE_DRIVE_AUTH_MODE.strip().lower()
        if mode == "oauth":
            return True
        if mode == "service_account":
            return False
        # Default "auto": use OAuth token whenever provided via env var or token file
        return bool(self._settings.GOOGLE_OAUTH_TOKEN_JSON) or os.path.exists(
            self._settings.GOOGLE_OAUTH_TOKEN_FILE
        )

    def _get_drive_credentials(self) -> Any:
        """Return OAuth2 user credentials for personal My Drive, or Service Account fallback."""
        if not self._should_use_oauth_for_drive():
            return self._get_credentials()

        using_env_token = bool(self._settings.GOOGLE_OAUTH_TOKEN_JSON)
        token_file = self._settings.GOOGLE_OAUTH_TOKEN_FILE

        if self._drive_oauth_creds is None:
            if using_env_token:
                info = json.loads(self._settings.GOOGLE_OAUTH_TOKEN_JSON or "")
                self._drive_oauth_creds = OAuthCredentials.from_authorized_user_info(
                    info,
                    scopes=DRIVE_OAUTH_SCOPES,
                )
            else:
                if not os.path.exists(token_file):
                    raise FileNotFoundError(
                        f"Google Drive OAuth token not found at '{token_file}'. "
                        "Run 'python auth_drive.py' once or set GOOGLE_OAUTH_TOKEN_JSON."
                    )
                self._drive_oauth_creds = OAuthCredentials.from_authorized_user_file(
                    token_file,
                    scopes=DRIVE_OAUTH_SCOPES,
                )

        if self._drive_oauth_creds.expired and self._drive_oauth_creds.refresh_token:
            self._drive_oauth_creds.refresh(GoogleAuthRequest())
            if not using_env_token:
                try:
                    with open(token_file, "w", encoding="utf-8") as fh:
                        fh.write(self._drive_oauth_creds.to_json())
                except OSError:
                    logger.debug(
                        "Skipped writing refreshed OAuth token to read-only path '%s'",
                        token_file,
                    )
            logger.info("Refreshed Google Drive OAuth2 token")

        return self._drive_oauth_creds

    def _sheets(self) -> Any:
        if self._sheets_service is None:
            self._sheets_service = build(
                "sheets",
                "v4",
                credentials=self._get_credentials(),
                cache_discovery=False,
            )
        return self._sheets_service

    def _drive(self) -> Any:
        creds = self._get_drive_credentials()
        if self._drive_service is None:
            self._drive_service = build(
                "drive",
                "v3",
                credentials=creds,
                cache_discovery=False,
            )
        return self._drive_service

    def _sheet_range(self, cell_range: str) -> str:
        """Safely quote sheet tab name for A1 notation."""
        escaped_name = self._settings.GOOGLE_SHEET_NAME.replace("'", "''")
        return f"'{escaped_name}'!{cell_range}"

    def ensure_header_row(self) -> None:
        """Write SHEET_HEADERS into row 1 if the worksheet is currently empty."""
        if self._header_verified:
            return

        sheets = self._sheets().spreadsheets().values()
        result = sheets.get(
            spreadsheetId=self._settings.GOOGLE_SPREADSHEET_ID,
            range=self._sheet_range("A1:Z1"),
        ).execute()

        if not result.get("values"):
            last_col = _col_index_to_letter(len(SHEET_HEADERS))
            sheets.update(
                spreadsheetId=self._settings.GOOGLE_SPREADSHEET_ID,
                range=self._sheet_range(f"A1:{last_col}1"),
                valueInputOption="RAW",
                body={"values": [SHEET_HEADERS]},
            ).execute()
            logger.info(
                "Initialized header row in sheet '%s'",
                self._settings.GOOGLE_SHEET_NAME,
            )

        self._header_verified = True

    def append_rework_record(
        self,
        record: ReworkRecord,
        *,
        group_id: str,
        user_id: str,
    ) -> int:
        """Append a ReworkRecord to Google Sheets and return the inserted 1-based row index."""
        self.ensure_header_row()

        row_values = record.to_sheet_row(
            tz_name=self._settings.TIMEZONE,
            group_id=group_id,
            user_id=user_id,
        )
        last_col = _col_index_to_letter(len(SHEET_HEADERS))

        response = (
            self._sheets()
            .spreadsheets()
            .values()
            .append(
                spreadsheetId=self._settings.GOOGLE_SPREADSHEET_ID,
                range=self._sheet_range(f"A:{last_col}"),
                valueInputOption="USER_ENTERED",
                insertDataOption="INSERT_ROWS",
                body={"values": [row_values]},
            )
            .execute()
        )

        updated_range = response.get("updates", {}).get("updatedRange", "")
        match = _ROW_RANGE_RE.search(updated_range)
        if not match:
            raise RuntimeError(
                f"Unable to determine inserted row index from Google Sheets response: {updated_range!r}"
            )

        row_index = int(match.group("row"))
        logger.info(
            "Appended rework record serial=%s to row=%d",
            record.serial_no_sewt or "-",
            row_index,
        )
        return row_index

    def find_recent_rework_row(
        self,
        *,
        group_id: str,
        user_id: str,
        ttl_seconds: int,
        now: Optional[datetime] = None,
    ) -> Optional[RecentSheetMatch]:
        """Fallback lookup in Google Sheets for serverless cold starts.

        Scans rows from the bottom of the sheet and returns the newest row created by
        (group_id, user_id) within `ttl_seconds`.
        """
        last_col = _col_index_to_letter(len(SHEET_HEADERS))
        result = (
            self._sheets()
            .spreadsheets()
            .values()
            .get(
                spreadsheetId=self._settings.GOOGLE_SPREADSHEET_ID,
                range=self._sheet_range(f"A:{last_col}"),
            )
            .execute()
        )
        rows: List[List[str]] = result.get("values", [])
        if len(rows) <= 1:
            return None

        ts_idx = SHEET_HEADERS.index("Timestamp")
        part_idx = SHEET_HEADERS.index("Wiring part")
        serial_idx = SHEET_HEADERS.index("Serial No.SEWT")
        img_idx = SHEET_HEADERS.index("Image URLs")
        user_idx = SHEET_HEADERS.index("LINE User ID")
        group_idx = SHEET_HEADERS.index("LINE Group ID")

        try:
            tz = ZoneInfo(self._settings.TIMEZONE)
        except ZoneInfoNotFoundError:
            tz = timezone.utc
        current_time = now or datetime.now(tz)

        normalized_group = (group_id or "direct").strip() or "direct"
        normalized_user = user_id.strip()

        # Scan bottom-up (row_index is 1-based; row 1 is header)
        for row_index in range(len(rows), 1, -1):
            row = rows[row_index - 1]
            row_user = row[user_idx].strip() if len(row) > user_idx else ""
            row_group = (row[group_idx].strip() if len(row) > group_idx else "") or "direct"
            if row_user != normalized_user or row_group != normalized_group:
                continue

            raw_ts = row[ts_idx] if len(row) > ts_idx else ""
            row_dt = _parse_sheet_timestamp(raw_ts, self._settings.TIMEZONE)
            if row_dt is None:
                continue

            age_seconds = (current_time - row_dt).total_seconds()
            if -30 <= age_seconds <= ttl_seconds:
                existing_raw = row[img_idx] if len(row) > img_idx else ""
                existing_urls = [u.strip() for u in existing_raw.splitlines() if u.strip()]
                return RecentSheetMatch(
                    row_index=row_index,
                    serial_no_sewt=row[serial_idx].strip() if len(row) > serial_idx else "",
                    wiring_part=row[part_idx].strip() if len(row) > part_idx else "",
                    image_urls=existing_urls,
                )

            # Since rows are appended chronologically, older matches for this user are expired
            if age_seconds > ttl_seconds:
                break

        return None

    def update_image_urls(self, row_index: int, image_urls: List[str]) -> None:
        """Update the 'Image URLs' cell for a given 1-based row index."""
        image_col_idx = SHEET_HEADERS.index("Image URLs") + 1
        col_letter = _col_index_to_letter(image_col_idx)
        cell_ref = self._sheet_range(f"{col_letter}{row_index}")

        self._sheets().spreadsheets().values().update(
            spreadsheetId=self._settings.GOOGLE_SPREADSHEET_ID,
            range=cell_ref,
            valueInputOption="USER_ENTERED",
            body={"values": [["\n".join(image_urls)]]},
        ).execute()

        logger.info(
            "Updated %d image URL(s) on sheet row=%d",
            len(image_urls),
            row_index,
        )

    def append_image_url(self, row_index: int, image_url: str) -> List[str]:
        """Read existing 'Image URLs' cell, append the new URL safely, and write back."""
        image_col_idx = SHEET_HEADERS.index("Image URLs") + 1
        col_letter = _col_index_to_letter(image_col_idx)
        cell_ref = self._sheet_range(f"{col_letter}{row_index}")

        existing = (
            self._sheets()
            .spreadsheets()
            .values()
            .get(
                spreadsheetId=self._settings.GOOGLE_SPREADSHEET_ID,
                range=cell_ref,
            )
            .execute()
            .get("values", [])
        )
        current_raw = existing[0][0] if existing and existing[0] else ""
        urls = [u.strip() for u in str(current_raw).splitlines() if u.strip()]
        if image_url not in urls:
            urls.append(image_url)

        self.update_image_urls(row_index, urls)
        return urls

    def upload_image_to_drive(
        self,
        image_bytes: bytes,
        *,
        filename: str,
        mime_type: str = "image/jpeg",
    ) -> str:
        """Upload raw image bytes to Google Drive and return the shareable view link."""
        drive = self._drive()
        file_metadata = {
            "name": filename,
            "parents": [self._settings.GOOGLE_DRIVE_FOLDER_ID],
        }
        media = MediaIoBaseUpload(
            io.BytesIO(image_bytes),
            mimetype=mime_type,
            resumable=False,
        )

        created = (
            drive.files()
            .create(
                body=file_metadata,
                media_body=media,
                fields="id, webViewLink",
                supportsAllDrives=True,
            )
            .execute()
        )
        file_id = created["id"]

        if self._settings.GOOGLE_DRIVE_MAKE_PUBLIC:
            drive.permissions().create(
                fileId=file_id,
                body={"type": "anyone", "role": "reader"},
                supportsAllDrives=True,
            ).execute()

        web_link = created.get("webViewLink") or f"https://drive.google.com/file/d/{file_id}/view"
        logger.info("Uploaded image '%s' to Google Drive file_id=%s", filename, file_id)
        return web_link
