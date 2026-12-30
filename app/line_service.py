"""LINE Messaging API integration service (webhook verification, media download, replies)."""

from __future__ import annotations

import logging
from typing import List, Tuple

from linebot.v3 import WebhookParser
from linebot.v3.messaging import (
    ApiClient,
    Configuration,
    MessagingApi,
    MessagingApiBlob,
    ReplyMessageRequest,
    TextMessage,
)
from linebot.v3.webhooks import Event, GroupSource, RoomSource, UserSource

from app.config import Settings

logger = logging.getLogger(__name__)


def detect_image_format(data: bytes) -> Tuple[str, str]:
    """Infer (mime_type, extension) from raw image header magic bytes."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", "gif"
    return "image/jpeg", "jpg"


def extract_source_ids(event: Event) -> Tuple[str, str]:
    """Extract (group_id, user_id) consistently across Group, Room, and 1-on-1 chats."""
    source = getattr(event, "source", None)
    user_id = getattr(source, "user_id", None) or "unknown_user"

    if isinstance(source, GroupSource) and source.group_id:
        return source.group_id, user_id
    if isinstance(source, RoomSource) and source.room_id:
        return f"room_{source.room_id}", user_id
    if isinstance(source, UserSource):
        return "direct", user_id

    group_id = getattr(source, "group_id", None) or getattr(source, "room_id", None) or "direct"
    return group_id, user_id


class LineService:
    """Wrapper around LINE Messaging API SDK v3."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._parser = WebhookParser(settings.LINE_CHANNEL_SECRET)
        self._configuration = Configuration(
            access_token=settings.LINE_CHANNEL_ACCESS_TOKEN
        )

    def parse_webhook(self, body: str, signature: str) -> List[Event]:
        """Validate X-Line-Signature and deserialize webhook events."""
        return list(self._parser.parse(body, signature))

    def download_image(self, message_id: str) -> Tuple[bytes, str, str]:
        """Download image binary content from LINE by message_id.

        Returns:
            Tuple of (image_bytes, mime_type, file_extension).
        """
        with ApiClient(self._configuration) as api_client:
            blob_api = MessagingApiBlob(api_client)
            content = blob_api.get_message_content(message_id=message_id)

        if isinstance(content, bytearray):
            image_bytes = bytes(content)
        elif isinstance(content, bytes):
            image_bytes = content
        else:
            image_bytes = bytes(content)

        mime_type, ext = detect_image_format(image_bytes)
        logger.info(
            "Downloaded LINE image message_id=%s size=%d bytes mime=%s",
            message_id,
            len(image_bytes),
            mime_type,
        )
        return image_bytes, mime_type, ext

    def reply_text(self, reply_token: str, text: str) -> None:
        """Reply to a LINE message if LINE_REPLY_ENABLED is true."""
        if not self._settings.LINE_REPLY_ENABLED or not reply_token:
            return

        try:
            with ApiClient(self._configuration) as api_client:
                messaging_api = MessagingApi(api_client)
                messaging_api.reply_message(
                    ReplyMessageRequest(
                        reply_token=reply_token,
                        messages=[TextMessage(text=text)],
                    )
                )
        except Exception:
            logger.exception("Failed to send LINE reply message")
