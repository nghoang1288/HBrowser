"""Unit tests for core.channel_metrics scraping/merge logic."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

ENGINE_DIR = Path(__file__).resolve().parents[1]
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from core.channel_metrics import (  # noqa: E402
    merge_channel_metrics,
    parse_compact_number,
    sync_account_metrics_on_context,
)


class ChannelMetricsTests(unittest.TestCase):
    def test_parse_compact_number_en_and_vi(self) -> None:
        self.assertEqual(parse_compact_number("1.2K"), 1200)
        self.assertEqual(parse_compact_number("3,5 Tr"), 3_500_000)
        self.assertEqual(parse_compact_number("5,6 N"), 5600)
        self.assertEqual(parse_compact_number("12 nghìn"), 12000)
        self.assertEqual(parse_compact_number("1,234"), 1234)
        self.assertEqual(parse_compact_number("2.345.678"), 2_345_678)
        self.assertIsNone(parse_compact_number(""))
        self.assertIsNone(parse_compact_number(None))

    def test_merge_channel_metrics_preserves_notes_and_guards(self) -> None:
        base_info = {
            "email": "acc@gmail.com",
            "email_note": "recovery note",
            "facebook_account": "Nguyen Van A",
            "facebook_url": "https://www.facebook.com/me",
            "long_note": "Do not overwrite this",
            "history": [{"recorded_at": "2026-12-01T00:00:00Z", "total_followers": 10}],
            "channels": [
                {
                    "platform": "youtube",
                    "name": "YT Main",
                    "url": "https://www.youtube.com/@ytmain",
                    "external_id": "",
                    "followers": 100,
                    "views": 50000,
                    "posts": 20,
                    "note": "keep yt note",
                },
                {
                    "platform": "tiktok",
                    "name": "TT Main",
                    "url": "https://www.tiktok.com/@ttmain",
                    "followers": 200,
                    "views": 10000,
                    "posts": 45,
                },
                {
                    "platform": "instagram",
                    "name": "IG Main",
                    "url": "https://www.instagram.com/igmain/",
                    "followers": 50,
                },
            ],
        }
        scraped = {
            0: {"status": "ok", "external_id": "UC1234567890abcd", "followers": 125, "views": 42000, "posts": 21},
            1: {"status": "ok", "followers": 240, "posts": 30},
            2: {"status": "login"},
        }
        merged, reports, blocked = merge_channel_metrics(base_info, scraped)

        self.assertEqual(merged["email"], "acc@gmail.com")
        self.assertEqual(merged["facebook_account"], "Nguyen Van A")
        self.assertEqual(merged["long_note"], "Do not overwrite this")
        self.assertEqual(len(merged["history"]), 1)
        self.assertTrue(merged["stats_updated_at"].endswith("Z"))

        yt = merged["channels"][0]
        self.assertEqual(yt["external_id"], "UC1234567890abcd")
        self.assertEqual(yt["followers"], 125)
        self.assertEqual(yt["views"], 50000)  # non-regression guard kept higher lifetime total
        self.assertEqual(yt["posts"], 21)
        self.assertEqual(yt["note"], "keep yt note")

        tt = merged["channels"][1]
        self.assertEqual(tt["followers"], 240)
        self.assertEqual(tt["posts"], 45)  # first-page grid count <= existing 45 is ignored

        self.assertEqual(blocked, ["instagram"])
        self.assertEqual(len(reports), 3)

    def test_sync_account_metrics_on_context_closes_tab(self) -> None:
        fake_page = MagicMock()
        fake_page.close = AsyncMock()
        fake_context = MagicMock()
        fake_context.new_page = AsyncMock(return_value=fake_page)

        acct = {
            "email": "x@gmail.com",
            "channels": [
                {"platform": "youtube", "name": "Ch1", "url": "https://www.youtube.com/@ch1", "followers": 10}
            ],
        }
        fake_yt = AsyncMock(return_value={"status": "ok", "followers": 42, "views": 900, "posts": 5})

        with patch.dict("core.channel_metrics._INSPECTORS", {"youtube": fake_yt}):
            res = asyncio.run(sync_account_metrics_on_context(fake_context, acct, quick=True))

        fake_context.new_page.assert_awaited_once()
        fake_yt.assert_awaited_once()
        fake_page.close.assert_awaited_once()
        self.assertTrue(res["ok"])
        self.assertEqual(res["updated_count"], 1)
        self.assertEqual(res["account_info"]["channels"][0]["followers"], 42)
        self.assertEqual(res["account_info"]["channels"][0]["views"], 900)


if __name__ == "__main__":
    unittest.main()
