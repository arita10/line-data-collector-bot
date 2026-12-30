"""Unit tests for app.parser (runs offline with no API keys or external services)."""

from __future__ import annotations

import unittest

from app.buffer import ReworkBuffer
from app.parser import SHEET_HEADERS, is_rework_message, parse_rework_message


SAMPLE_STANDARD_MESSAGE = """
Issue at : Final Inspection Line 2
Rotation : A
Wiring part : N1WB-14401-AB
Serial No.SEWT : SEWT-20250520-0048
Model Ford : P703 Ranger
Issue + Connector Number : Terminal bent / C102
Responsibility : Assembly Team A
Date of edit : 20/05/2025
""".strip()


SAMPLE_VARIANT_AND_THAI_MESSAGE = """
🔧 Rework Report
- Issue at：QA Gate 1
- Rotation = Shift B
- Wiring Part No. : 14A005-BA
- Serial No SEWT : SEWT998877
- Model Ford : Everest U704
- Issue : ขา Terminal งอ หลุดล็อก
- Connector Number : C204-A
- Responsibility : สมชาย (Production)
- Date of Edit : 2025-05-21
""".strip()


SAMPLE_PARTIAL_EMPTY_FIELDS = """
Issue at : Sub-Assembly
Rotation :
Wiring part : MB3T-14401-CC
Serial No.SEWT : SEWT-20250522-0101
Model Ford : P703
Issue + Connector Number : Broken lock C310
Responsibility :
Date of edit : 22/05/2025
""".strip()


class TestReworkParser(unittest.TestCase):
    """Test suite verifying Regex parsing and Google Sheets row mapping."""

    def test_parse_standard_rework_message(self) -> None:
        self.assertTrue(is_rework_message(SAMPLE_STANDARD_MESSAGE))

        record = parse_rework_message(SAMPLE_STANDARD_MESSAGE)
        self.assertIsNotNone(record)
        assert record is not None

        self.assertEqual(record.issue_at, "Final Inspection Line 2")
        self.assertEqual(record.rotation, "A")
        self.assertEqual(record.wiring_part, "N1WB-14401-AB")
        self.assertEqual(record.serial_no_sewt, "SEWT-20250520-0048")
        self.assertEqual(record.model_ford, "P703 Ranger")
        self.assertEqual(record.issue_connector, "Terminal bent / C102")
        self.assertEqual(record.responsibility, "Assembly Team A")
        self.assertEqual(record.date_of_edit, "20/05/2025")
        self.assertEqual(record.matched_fields, 8)

    def test_parse_variant_labels_thai_text_and_split_issue_connector(self) -> None:
        record = parse_rework_message(SAMPLE_VARIANT_AND_THAI_MESSAGE)
        self.assertIsNotNone(record)
        assert record is not None

        self.assertEqual(record.issue_at, "QA Gate 1")
        self.assertEqual(record.rotation, "Shift B")
        self.assertEqual(record.wiring_part, "14A005-BA")
        self.assertEqual(record.serial_no_sewt, "SEWT998877")
        self.assertEqual(record.model_ford, "Everest U704")
        self.assertEqual(record.issue_connector, "ขา Terminal งอ หลุดล็อก (C204-A)")
        self.assertEqual(record.responsibility, "สมชาย (Production)")
        self.assertEqual(record.date_of_edit, "2025-05-21")

    def test_empty_field_values_do_not_bleed_into_next_line(self) -> None:
        record = parse_rework_message(SAMPLE_PARTIAL_EMPTY_FIELDS)
        self.assertIsNotNone(record)
        assert record is not None

        self.assertEqual(record.issue_at, "Sub-Assembly")
        self.assertEqual(record.rotation, "")
        self.assertEqual(record.wiring_part, "MB3T-14401-CC")
        self.assertEqual(record.serial_no_sewt, "SEWT-20250522-0101")
        self.assertEqual(record.model_ford, "P703")
        self.assertEqual(record.issue_connector, "Broken lock C310")
        self.assertEqual(record.responsibility, "")
        self.assertEqual(record.date_of_edit, "22/05/2025")

    def test_ignore_casual_chat_messages(self) -> None:
        for msg in [
            "",
            "รับทราบครับ ขอบคุณมาก",
            "ส่งงานเรียบร้อยแล้วครับ",
            "Issue at : Line 1",  # Only 1 field -> below threshold
        ]:
            self.assertFalse(is_rework_message(msg))
            self.assertIsNone(parse_rework_message(msg))

    def test_to_sheet_row_matches_google_sheets_headers(self) -> None:
        record = parse_rework_message(SAMPLE_STANDARD_MESSAGE)
        assert record is not None

        row = record.to_sheet_row(
            timestamp="2025-05-20 14:30:00",
            image_urls=[
                "https://drive.google.com/file/d/img1/view",
                "https://drive.google.com/file/d/img2/view",
            ],
            user_id="U1234567890",
            group_id="C0987654321",
        )

        self.assertEqual(len(row), len(SHEET_HEADERS))
        mapped = dict(zip(SHEET_HEADERS, row))

        self.assertEqual(mapped["Timestamp"], "2025-05-20 14:30:00")
        self.assertEqual(mapped["Issue at"], "Final Inspection Line 2")
        self.assertEqual(mapped["Rotation"], "A")
        self.assertEqual(mapped["Wiring part"], "N1WB-14401-AB")
        self.assertEqual(mapped["Serial No.SEWT"], "SEWT-20250520-0048")
        self.assertEqual(mapped["Model Ford"], "P703 Ranger")
        self.assertEqual(mapped["Issue + Connector Number"], "Terminal bent / C102")
        self.assertEqual(mapped["Responsibility"], "Assembly Team A")
        self.assertEqual(mapped["Date of edit"], "20/05/2025")
        self.assertEqual(
            mapped["Image URLs"],
            "https://drive.google.com/file/d/img1/view\nhttps://drive.google.com/file/d/img2/view",
        )
        self.assertEqual(mapped["LINE User ID"], "U1234567890")
        self.assertEqual(mapped["LINE Group ID"], "C0987654321")


class TestReworkBufferTTL(unittest.TestCase):
    """Offline tests verifying group_id + user_id correlation and 120s TTL expiry."""

    def test_buffer_matches_and_expires_after_ttl(self) -> None:
        fake_now = [1000.0]
        buffer = ReworkBuffer(ttl_seconds=120, clock=lambda: fake_now[0])
        record = parse_rework_message(SAMPLE_STANDARD_MESSAGE)
        assert record is not None

        buffer.put(group_id="G1", user_id="U1", row_index=5, record=record)

        # Hit within 120s
        fake_now[0] = 1050.0
        entry = buffer.attach_image(
            group_id="G1",
            user_id="U1",
            image_url="https://drive.google.com/file/d/abc/view",
            refresh_ttl=False,
        )
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry.row_index, 5)
        self.assertEqual(entry.image_urls, ["https://drive.google.com/file/d/abc/view"])

        # Different user in same group should not collide
        self.assertIsNone(buffer.get("G1", "U2"))

        # Expired at t >= 1120.0
        fake_now[0] = 1120.0
        self.assertIsNone(buffer.get("G1", "U1"))
        self.assertEqual(buffer.active_count(), 0)


class TestServerlessAndBilingualHelpers(unittest.TestCase):
    """Offline tests for bilingual welcome message and serverless timestamp helpers."""

    def test_welcome_message_contains_thai_and_english(self) -> None:
        from app.main import build_welcome_message

        msg = build_welcome_message(120)
        self.assertIn("สวัสดีครับ", msg)
        self.assertIn("Hello!", msg)
        self.assertIn("Serial No.SEWT", msg)
        self.assertIn("120", msg)

    def test_vercel_entrypoint_exposes_fastapi_app(self) -> None:
        from api.index import app as vercel_app
        from app.main import app as main_app

        self.assertIs(vercel_app, main_app)

    def test_parse_sheet_timestamp_helper(self) -> None:
        from app.google_service import _parse_sheet_timestamp

        dt = _parse_sheet_timestamp("2026-12-30 01:16:50", "Asia/Bangkok")
        self.assertIsNotNone(dt)
        assert dt is not None
        self.assertEqual(dt.year, 2026)
        self.assertEqual(dt.hour, 1)
        self.assertIsNone(_parse_sheet_timestamp("", "Asia/Bangkok"))


if __name__ == "__main__":
    unittest.main()
