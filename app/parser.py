"""Regex-based parser for LINE Rework text messages."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Canonical column order for Google Sheets
SHEET_HEADERS: List[str] = [
    "Timestamp",
    "Issue at",
    "Rotation",
    "Wiring part",
    "Serial No.SEWT",
    "Model Ford",
    "Issue + Connector Number",
    "Responsibility",
    "Date of edit",
    "Image URLs",
    "LINE User ID",
    "LINE Group ID",
]

# Minimum matched rework fields required to classify a LINE text as a rework report
MIN_REQUIRED_FIELDS = 3

# Ordered field label regex patterns (line-anchored, case-insensitive).
# Supports optional bullet/number prefixes (e.g. "- ", "• ", "1. ") and
# separators such as ":", "：", or "=".
_PREFIX = r"^[ \t]*(?:[-*•▪▫✅📌🔧⚠️]|[0-9]+[.)])*[ \t]*"
_SEP = r"[ \t]*[:：=][ \t]*"

FIELD_PATTERNS: Dict[str, re.Pattern[str]] = {
    "issue_at": re.compile(
        rf"{_PREFIX}Issue\s*at{_SEP}(?P<value>.*)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "rotation": re.compile(
        rf"{_PREFIX}Rotation{_SEP}(?P<value>.*)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "wiring_part": re.compile(
        rf"{_PREFIX}Wiring\s*part(?:\s*No\.?)?{_SEP}(?P<value>.*)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "serial_no_sewt": re.compile(
        rf"{_PREFIX}(?:Serial\s*No\.?\s*SEWT|S/N\s*SEWT|Serial\s*SEWT){_SEP}(?P<value>.*)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "model_ford": re.compile(
        rf"{_PREFIX}Model\s*Ford{_SEP}(?P<value>.*)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "issue_connector": re.compile(
        rf"{_PREFIX}Issue\s*(?:\+|&|/|and)\s*Connector(?:\s*(?:Number|No\.?))?{_SEP}(?P<value>.*)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    # Fallback patterns when operators write Issue and Connector Number on separate lines
    "issue_only": re.compile(
        rf"{_PREFIX}Issue(?!\s*at\b)(?!\s*(?:\+|&|/|and)\s*Connector){_SEP}(?P<value>.*)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "connector_only": re.compile(
        rf"{_PREFIX}Connector(?:\s*(?:Number|No\.?))?{_SEP}(?P<value>.*)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "responsibility": re.compile(
        rf"{_PREFIX}Responsibilit(?:y|ies){_SEP}(?P<value>.*)$",
        re.IGNORECASE | re.MULTILINE,
    ),
    "date_of_edit": re.compile(
        rf"{_PREFIX}Date\s*(?:of\s*)?edit{_SEP}(?P<value>.*)$",
        re.IGNORECASE | re.MULTILINE,
    ),
}


@dataclass
class ReworkRecord:
    """Structured rework data extracted from a LINE message."""

    issue_at: str = ""
    rotation: str = ""
    wiring_part: str = ""
    serial_no_sewt: str = ""
    model_ford: str = ""
    issue_connector: str = ""
    responsibility: str = ""
    date_of_edit: str = ""
    raw_text: str = ""
    matched_fields: int = field(default=0, repr=False)

    def to_sheet_row(
        self,
        *,
        timestamp: Optional[str] = None,
        tz_name: str = "Asia/Bangkok",
        image_urls: Optional[List[str]] = None,
        user_id: str = "",
        group_id: str = "",
    ) -> List[str]:
        """Convert this record into a list ordered strictly by SHEET_HEADERS."""
        ts = timestamp or _current_timestamp(tz_name)
        joined_images = "\n".join(image_urls) if image_urls else ""

        return [
            ts,
            self.issue_at,
            self.rotation,
            self.wiring_part,
            self.serial_no_sewt,
            self.model_ford,
            self.issue_connector,
            self.responsibility,
            self.date_of_edit,
            joined_images,
            user_id,
            group_id,
        ]


def _current_timestamp(tz_name: str = "Asia/Bangkok") -> str:
    """Return formatted current timestamp string in the configured timezone."""
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = timezone.utc
    return datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")


def _clean_value(raw: str) -> str:
    """Normalize whitespace inside a captured field value."""
    return re.sub(r"[ \t]+", " ", raw).strip()


def _extract_field(text: str, pattern: re.Pattern[str]) -> Optional[str]:
    """Return cleaned matched value or None if the field label does not exist."""
    match = pattern.search(text)
    if not match:
        return None
    return _clean_value(match.group("value"))


def is_rework_message(text: str, min_fields: int = MIN_REQUIRED_FIELDS) -> bool:
    """Return True if the message matches enough rework field labels."""
    if not text or not text.strip():
        return False

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    matched = 0

    primary_keys = (
        "issue_at",
        "rotation",
        "wiring_part",
        "serial_no_sewt",
        "model_ford",
        "responsibility",
        "date_of_edit",
    )
    for key in primary_keys:
        if FIELD_PATTERNS[key].search(normalized):
            matched += 1

    if (
        FIELD_PATTERNS["issue_connector"].search(normalized)
        or FIELD_PATTERNS["issue_only"].search(normalized)
        or FIELD_PATTERNS["connector_only"].search(normalized)
    ):
        matched += 1

    return matched >= min_fields


def parse_rework_message(
    text: str,
    min_fields: int = MIN_REQUIRED_FIELDS,
) -> Optional[ReworkRecord]:
    """Parse a raw LINE text message into a ReworkRecord.

    Returns None if the text is not recognized as a rework report.
    """
    if not text or not text.strip():
        return None

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")

    extracted: Dict[str, Optional[str]] = {
        key: _extract_field(normalized, pattern)
        for key, pattern in FIELD_PATTERNS.items()
    }

    # Combine Issue + Connector Number whether supplied on one line or two lines
    issue_connector = extracted["issue_connector"]
    if issue_connector is None:
        issue_only = extracted["issue_only"]
        connector_only = extracted["connector_only"]
        if issue_only and connector_only:
            issue_connector = f"{issue_only} ({connector_only})"
        elif issue_only is not None:
            issue_connector = issue_only
        elif connector_only is not None:
            issue_connector = connector_only

    core_values = {
        "issue_at": extracted["issue_at"],
        "rotation": extracted["rotation"],
        "wiring_part": extracted["wiring_part"],
        "serial_no_sewt": extracted["serial_no_sewt"],
        "model_ford": extracted["model_ford"],
        "issue_connector": issue_connector,
        "responsibility": extracted["responsibility"],
        "date_of_edit": extracted["date_of_edit"],
    }

    matched_count = sum(1 for value in core_values.values() if value is not None)
    if matched_count < min_fields:
        return None

    return ReworkRecord(
        issue_at=core_values["issue_at"] or "",
        rotation=core_values["rotation"] or "",
        wiring_part=core_values["wiring_part"] or "",
        serial_no_sewt=core_values["serial_no_sewt"] or "",
        model_ford=core_values["model_ford"] or "",
        issue_connector=core_values["issue_connector"] or "",
        responsibility=core_values["responsibility"] or "",
        date_of_edit=core_values["date_of_edit"] or "",
        raw_text=text,
        matched_fields=matched_count,
    )
