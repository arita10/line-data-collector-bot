"""FastAPI entrypoint and real-time webhook orchestration for the LINE Rework Pipeline."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import List

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request, status
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.webhooks import (
    Event,
    FollowEvent,
    ImageMessageContent,
    JoinEvent,
    MessageEvent,
    TextMessageContent,
)

from app.buffer import ReworkBuffer
from app.config import Settings, get_settings
from app.google_service import GoogleService
from app.line_service import LineService, extract_source_ids
from app.parser import parse_rework_message

settings: Settings = get_settings()

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)

# Core service singletons
rework_buffer = ReworkBuffer(
    ttl_seconds=settings.BUFFER_TTL_SECONDS,
    max_size=settings.BUFFER_MAX_SIZE,
)
line_service = LineService(settings)
google_service = GoogleService(settings)

app = FastAPI(
    title="LINE Rework Real-time Pipeline",
    version="1.1.0",
    description="Real-time webhook pipeline ingesting LINE Rework reports & images into Google Sheets and Google Drive.",
)

HELP_COMMANDS = {"help", "/help", "template", "/template", "วิธีใช้", "รูปแบบ"}


def build_welcome_message(ttl_seconds: int) -> str:
    """Build bilingual (Thai + English) welcome and usage guide message."""
    return (
        "สวัสดีครับ! บอทบันทึกข้อมูล Rework อัตโนมัติพร้อมใช้งานแล้ว\n"
        "Hello! The LINE Rework Auto-Logger Bot is ready.\n\n"
        "กรุณาส่งข้อมูลตามรูปแบบนี้ / Please send reports in this format:\n"
        "Issue at : ...\n"
        "Rotation : ...\n"
        "Wiring part : ...\n"
        "Serial No.SEWT : ...\n"
        "Model Ford : ...\n"
        "Issue + Connector Number : ...\n"
        "Responsibility : ...\n"
        "Date of edit : ...\n\n"
        f"หลังส่งข้อความ สามารถส่งรูปภาพประกอบตามมาได้ภายใน {ttl_seconds} วินาที\n"
        f"(You may send follow-up photos within {ttl_seconds} seconds after the text.)\n\n"
        "พิมพ์ 'help' หรือ 'รูปแบบ' เพื่อดูตัวอย่างอีกครั้ง / Type 'help' or 'template' anytime."
    )


def _sanitize_filename_part(value: str, fallback: str = "NA") -> str:
    """Keep filenames safe for Google Drive and local filesystems."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip()).strip("_")
    return cleaned[:40] if cleaned else fallback


def _handle_welcome_event(event: FollowEvent | JoinEvent) -> None:
    """Send bilingual welcome instructions when bot is added as friend or invited to a group."""
    reply_token = getattr(event, "reply_token", "")
    if reply_token:
        line_service.reply_text(
            reply_token,
            build_welcome_message(settings.BUFFER_TTL_SECONDS),
        )


def _handle_text_event(event: MessageEvent) -> None:
    """Parse a rework text message, write to Google Sheets, and cache row reference."""
    assert isinstance(event.message, TextMessageContent)
    text = event.message.text
    group_id, user_id = extract_source_ids(event)

    if text.strip().lower() in HELP_COMMANDS:
        line_service.reply_text(
            event.reply_token,
            build_welcome_message(settings.BUFFER_TTL_SECONDS),
        )
        return

    record = parse_rework_message(text)
    if record is None:
        logger.debug(
            "Ignored non-rework text message from group=%s user=%s",
            group_id,
            user_id,
        )
        return

    row_index = google_service.append_rework_record(
        record,
        group_id=group_id,
        user_id=user_id,
    )
    rework_buffer.put(
        group_id=group_id,
        user_id=user_id,
        row_index=row_index,
        record=record,
    )

    reply_body = (
        f"บันทึกข้อมูล Rework เรียบร้อย / Rework saved (Row {row_index})\n"
        f"- Serial No.SEWT: {record.serial_no_sewt or '-'}\n"
        f"- Wiring part: {record.wiring_part or '-'}\n"
        f"ส่งรูปภาพตามมาได้ภายใน {settings.BUFFER_TTL_SECONDS} วินาที / "
        f"Send follow-up photos within {settings.BUFFER_TTL_SECONDS}s"
    )
    line_service.reply_text(event.reply_token, reply_body)


def _handle_image_event(event: MessageEvent) -> None:
    """Match an incoming LINE image with the user's recent rework record and upload to Drive."""
    assert isinstance(event.message, ImageMessageContent)
    group_id, user_id = extract_source_ids(event)
    message_id = event.message.id

    row_index: int
    serial_no: str
    wiring_part: str

    buffered = rework_buffer.get(group_id, user_id)
    if buffered is not None:
        row_index = buffered.row_index
        serial_no = buffered.record.serial_no_sewt
        wiring_part = buffered.record.wiring_part
    else:
        # Serverless fallback (e.g. Vercel cold start / separate container): look up recent row in Sheet
        sheet_match = google_service.find_recent_rework_row(
            group_id=group_id,
            user_id=user_id,
            ttl_seconds=settings.BUFFER_TTL_SECONDS,
        )
        if sheet_match is None:
            logger.info(
                "No active rework record for group=%s user=%s; skipping image message_id=%s",
                group_id,
                user_id,
                message_id,
            )
            return
        row_index = sheet_match.row_index
        serial_no = sheet_match.serial_no_sewt
        wiring_part = sheet_match.wiring_part

    image_bytes, mime_type, ext = line_service.download_image(message_id)

    ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    serial_tag = _sanitize_filename_part(serial_no, fallback="NO_SERIAL")
    part_tag = _sanitize_filename_part(wiring_part, fallback="NO_PART")
    filename = f"{ts_tag}_{serial_tag}_{part_tag}_{message_id}.{ext}"

    drive_url = google_service.upload_image_to_drive(
        image_bytes,
        filename=filename,
        mime_type=mime_type,
    )

    rework_buffer.attach_image(
        group_id=group_id,
        user_id=user_id,
        image_url=drive_url,
        refresh_ttl=True,
    )
    image_urls = google_service.append_image_url(row_index, drive_url)

    reply_body = (
        f"แนบรูปภาพที่ {len(image_urls)} เรียบร้อย / Photo #{len(image_urls)} attached (Row {row_index})\n"
        f"- Serial No.SEWT: {serial_no or '-'}"
    )
    line_service.reply_text(event.reply_token, reply_body)


def process_events(events: List[Event]) -> None:
    """Process LINE webhook events sequentially."""
    for event in events:
        try:
            if isinstance(event, (FollowEvent, JoinEvent)):
                _handle_welcome_event(event)
            elif isinstance(event, MessageEvent):
                if isinstance(event.message, TextMessageContent):
                    _handle_text_event(event)
                elif isinstance(event.message, ImageMessageContent):
                    _handle_image_event(event)
        except Exception:
            logger.exception("Error processing LINE event: %s", type(event).__name__)


@app.get("/")
def root() -> dict:
    """Root endpoint confirming service availability."""
    return {
        "service": "LINE Rework Real-time Pipeline",
        "status": "ok",
        "webhook_path": "/webhook/line",
        "health_path": "/health",
    }


@app.get("/health")
def health_check() -> dict:
    """Health check endpoint for monitoring and readiness probes."""
    return {
        "status": "ok",
        "environment": settings.APP_ENV,
        "sync_webhook_processing": settings.use_sync_webhook(),
        "buffer_active_entries": rework_buffer.active_count(),
        "buffer_ttl_seconds": settings.BUFFER_TTL_SECONDS,
    }


@app.post("/webhook/line", status_code=status.HTTP_200_OK)
async def line_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_line_signature: str = Header(default="", alias="X-Line-Signature"),
) -> dict:
    """Receive LINE Messaging API webhook events."""
    if not x_line_signature:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing X-Line-Signature header",
        )

    body_bytes = await request.body()
    body_text = body_bytes.decode("utf-8")

    try:
        events = line_service.parse_webhook(body_text, x_line_signature)
    except InvalidSignatureError as exc:
        logger.warning("Rejected LINE webhook with invalid signature")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid LINE signature",
        ) from exc

    if settings.use_sync_webhook():
        process_events(events)
        return {"status": "processed", "events_received": len(events)}

    background_tasks.add_task(process_events, events)
    return {"status": "accepted", "events_received": len(events)}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.APP_HOST,
        port=settings.APP_PORT,
        reload=settings.APP_ENV == "development",
    )
