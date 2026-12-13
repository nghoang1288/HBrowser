"""Unit tests for TikTok Studio screenshot resilience and schedule picker fixes."""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock

ENGINE_DIR = Path(__file__).resolve().parents[1]
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from core.human_controller import HumanController  # noqa: E402
from platforms.mbs_common import (  # noqa: E402
    _find_mbs_footer_next,
    _is_mbs_confirmation_text,
    _verify_mbs_schedule_readback,
    advance_mbs_steps,
    attach_video_and_caption,
)
from platforms.tiktok import _apply_schedule, _click_popover_item, _matches_picked_date_time  # noqa: E402
from platforms.youtube import _advance_to_visibility, _open_schedule_section  # noqa: E402


class TikTokScreenshotTests(unittest.TestCase):
    def test_safe_screenshot_success(self) -> None:
        async def _run() -> str:
            with tempfile.TemporaryDirectory() as td:
                shot = Path(td) / "sub" / "ok.png"
                ctrl = HumanController("tiktok")
                page = MagicMock()
                page.screenshot = AsyncMock(return_value=None)
                ctrl.page = page
                return await ctrl.safe_screenshot(shot, full_page=False, timeout=5000)

        out = asyncio.run(_run())
        self.assertTrue(out.endswith("ok.png"))

    def test_safe_screenshot_cdp_fallback_on_playwright_timeout(self) -> None:
        sample_bytes = b"\x89PNG\r\n\x1a\nfakepng"
        b64 = base64.b64encode(sample_bytes).decode("ascii")

        async def _run() -> tuple[str, bytes, bool]:
            with tempfile.TemporaryDirectory() as td:
                shot = Path(td) / "fallback.png"
                ctrl = HumanController("tiktok")
                cdp = MagicMock()
                cdp.send = AsyncMock(return_value={"data": b64})
                cdp.detach = AsyncMock(return_value=None)
                context = MagicMock()
                context.new_cdp_session = AsyncMock(return_value=cdp)
                page = MagicMock()
                page.screenshot = AsyncMock(side_effect=TimeoutError("Page.screenshot: Timeout 15000ms"))
                page.context = context
                ctrl.page = page
                out = await ctrl.safe_screenshot(shot, full_page=False, timeout=5000)
                return out, shot.read_bytes(), cdp.detach.called

        out, written, detached = asyncio.run(_run())
        self.assertTrue(out.endswith("fallback.png"))
        self.assertEqual(written, sample_bytes)
        self.assertTrue(detached)

    def test_safe_screenshot_double_failure_returns_empty_without_raising(self) -> None:
        async def _run() -> str:
            with tempfile.TemporaryDirectory() as td:
                shot = Path(td) / "fail.png"
                ctrl = HumanController("tiktok")
                cdp = MagicMock()
                cdp.send = AsyncMock(side_effect=RuntimeError("cdp failed"))
                cdp.detach = AsyncMock(return_value=None)
                context = MagicMock()
                context.new_cdp_session = AsyncMock(return_value=cdp)
                page = MagicMock()
                page.screenshot = AsyncMock(side_effect=TimeoutError("playwright failed"))
                page.context = context
                ctrl.page = page
                return await ctrl.safe_screenshot(shot, full_page=False, timeout=5000)

        out = asyncio.run(_run())
        self.assertEqual(out, "")


class TikTokScheduleMatchingTests(unittest.TestCase):
    def test_matches_picked_date_time_variants_and_mismatches(self) -> None:
        dt_2300 = datetime(2026, 11, 25, 23, 0)
        dt_2100 = datetime(2026, 11, 25, 21, 0)
        dt_0730 = datetime(2026, 11, 25, 7, 30)
        dt_0930 = datetime(2026, 11, 25, 9, 30)

        self.assertTrue(_matches_picked_date_time(dt_2300, "25 tháng 11, 2026", "23:00", is_tux=False))
        self.assertTrue(_matches_picked_date_time(dt_2100, "25 tháng 11, 2...", "21:00", is_tux=False))
        self.assertTrue(_matches_picked_date_time(dt_0730, "Nov 25, 2026", "07:30", is_tux=False))
        self.assertTrue(_matches_picked_date_time(dt_0930, "2026-11-25", "09:30", is_tux=True))

        # Time & date mismatches must fail
        self.assertFalse(_matches_picked_date_time(dt_2100, "25 tháng 11, 2...", "21:40", is_tux=False))
        self.assertFalse(_matches_picked_date_time(dt_2100, "24 tháng 11, 2...", "21:00", is_tux=False))
        self.assertFalse(_matches_picked_date_time(dt_2100, "25 tháng 12, 2026", "21:00", is_tux=False))
        self.assertFalse(_matches_picked_date_time(dt_0930, "2026-11-24", "09:30", is_tux=True))


class TikTokPopoverClickTests(unittest.TestCase):
    def test_click_popover_item_unobstructed_uses_motion_without_dom_click(self) -> None:
        async def _run() -> tuple[bool, bool, bool, bool]:
            ctrl = HumanController("tiktok")
            ctrl.page = MagicMock()
            ctrl._pointer_ready = True
            motion = MagicMock()
            motion.glide_to = AsyncMock(return_value=None)
            motion.tap = AsyncMock(return_value=None)
            ctrl.motion = motion

            loc = MagicMock()
            loc.wait_for = AsyncMock(return_value=None)
            loc.evaluate = AsyncMock(
                side_effect=[
                    True,  # inner scroll container script
                    {"ok": True, "cx": 310.0, "cy": 420.0, "w": 44.0},  # bounds & elementFromPoint check
                ]
            )

            ok = await _click_popover_item(ctrl, loc, "minute 30")
            return ok, loc.wait_for.called, motion.glide_to.called, motion.tap.called

        ok, waited, glided, tapped = asyncio.run(_run())
        self.assertTrue(ok)
        self.assertTrue(waited)
        self.assertTrue(glided)
        self.assertTrue(tapped)

    def test_click_popover_item_obstructed_falls_back_to_dom_click(self) -> None:
        async def _run() -> tuple[bool, int, bool]:
            ctrl = HumanController("tiktok")
            ctrl.page = MagicMock()
            ctrl._pointer_ready = True
            motion = MagicMock()
            motion.glide_to = AsyncMock(return_value=None)
            motion.tap = AsyncMock(return_value=None)
            ctrl.motion = motion

            loc = MagicMock()
            loc.wait_for = AsyncMock(return_value=None)
            loc.evaluate = AsyncMock(
                side_effect=[
                    False,
                    {"ok": False, "cx": 310.0, "cy": 420.0},
                    None,  # fallback el => el.click()
                ]
            )

            ok = await _click_popover_item(ctrl, loc, "hour 23")
            return ok, loc.evaluate.call_count, motion.glide_to.called

        ok, eval_count, glided = asyncio.run(_run())
        self.assertTrue(ok)
        self.assertEqual(eval_count, 3)
        self.assertFalse(glided)


class MbsUploadAndScheduleTests(unittest.TestCase):
    def test_upload_via_cdp_file_chooser_bypasses_50mb_limit(self) -> None:
        async def _run() -> tuple[bool, list[tuple[str, dict]], bool]:
            ctrl = HumanController("facebook")
            handlers: dict[str, object] = {}
            cdp_calls: list[tuple[str, dict]] = []

            async def _send(method: str, params: dict | None = None) -> dict:
                cdp_calls.append((method, params or {}))
                return {}

            cdp = MagicMock()
            cdp.on = MagicMock(side_effect=lambda ev, fn: handlers.__setitem__(ev, fn))
            cdp.send = AsyncMock(side_effect=_send)
            cdp.detach = AsyncMock(return_value=None)
            context = MagicMock()
            context.new_cdp_session = AsyncMock(return_value=cdp)
            page = MagicMock()
            page.context = context
            ctrl.page = page

            with tempfile.TemporaryDirectory() as td:
                video = Path(td) / "big_77mb.mp4"
                video.write_bytes(b"00")

                async def _trigger() -> None:
                    handlers["Page.fileChooserOpened"]({"backendNodeId": 4242, "mode": "selectSingle"})

                ok = await ctrl.upload_via_cdp_file_chooser(_trigger, video, timeout=1.0)
                return ok, cdp_calls, cdp.detach.await_count == 1

        ok, calls, detached = asyncio.run(_run())
        self.assertTrue(ok)
        self.assertTrue(detached)
        self.assertIn(("Page.setInterceptFileChooserDialog", {"enabled": True}), calls)
        self.assertIn(("Page.setInterceptFileChooserDialog", {"enabled": False}), calls)
        set_files = [p for m, p in calls if m == "DOM.setFileInputFiles"]
        self.assertEqual(len(set_files), 1)
        self.assertEqual(set_files[0]["backendNodeId"], 4242)
        self.assertTrue(set_files[0]["files"][0].endswith("big_77mb.mp4"))

    def test_upload_via_cdp_file_chooser_cleans_up_on_timeout(self) -> None:
        async def _run() -> tuple[bool, list[tuple[str, dict]], bool]:
            ctrl = HumanController("facebook")
            cdp_calls: list[tuple[str, dict]] = []

            async def _send(method: str, params: dict | None = None) -> dict:
                cdp_calls.append((method, params or {}))
                return {}

            cdp = MagicMock()
            cdp.on = MagicMock()
            cdp.send = AsyncMock(side_effect=_send)
            cdp.detach = AsyncMock(return_value=None)
            context = MagicMock()
            context.new_cdp_session = AsyncMock(return_value=cdp)
            page = MagicMock()
            page.context = context
            ctrl.page = page

            async def _noop_trigger() -> None:
                return None

            ok = await ctrl.upload_via_cdp_file_chooser(_noop_trigger, "missing.mp4", timeout=0.05)
            return ok, cdp_calls, cdp.detach.await_count == 1

        ok, calls, detached = asyncio.run(_run())
        self.assertFalse(ok)
        self.assertTrue(detached)
        self.assertIn(("Page.setInterceptFileChooserDialog", {"enabled": False}), calls)

    def test_verify_mbs_schedule_readback_english_ampm(self) -> None:
        dt_am = datetime(2026, 11, 25, 7, 30)
        # Repro case where timeBlock only captured '07' while merVal captures 'AM'
        self.assertTrue(
            _verify_mbs_schedule_readback(
                dt_am,
                {"dateVal": "Nov 25, 2026", "hrVal": "07", "mnVal": "30", "merVal": "AM", "timeBlock": "07"},
                has_mer=True,
                target_hour=7,
                target_ampm="AM",
            )
        )
        # Full timeBlock container containing AM
        self.assertTrue(
            _verify_mbs_schedule_readback(
                dt_am,
                {"dateVal": "Nov 25, 2026", "hrVal": "07", "mnVal": "30", "merVal": "", "timeBlock": "07 : 30 AM"},
                has_mer=True,
            )
        )
        # Afternoon PM and wrong AM rejection
        dt_pm = datetime(2026, 11, 25, 19, 30)
        self.assertTrue(
            _verify_mbs_schedule_readback(
                dt_pm,
                {"dateVal": "Nov 25, 2026", "hrVal": "07", "mnVal": "30", "merVal": "PM", "timeBlock": "07 : 30 PM"},
                has_mer=True,
            )
        )
        self.assertFalse(
            _verify_mbs_schedule_readback(
                dt_pm,
                {"dateVal": "Nov 25, 2026", "hrVal": "07", "mnVal": "30", "merVal": "AM", "timeBlock": "07 : 30 AM"},
                has_mer=True,
            )
        )

    def test_verify_mbs_schedule_readback_vietnamese_24h(self) -> None:
        dt = datetime(2026, 11, 25, 19, 30)
        self.assertTrue(
            _verify_mbs_schedule_readback(
                dt,
                {"dateVal": "25/11/2026", "hrVal": "19", "mnVal": "30", "merVal": "", "timeBlock": "19:30"},
                has_mer=False,
            )
        )
        self.assertFalse(
            _verify_mbs_schedule_readback(
                dt,
                {"dateVal": "25/11/2026", "hrVal": "20", "mnVal": "30", "merVal": "", "timeBlock": "20:30"},
                has_mer=False,
            )
        )

    def test_is_mbs_confirmation_text_english_and_vietnamese(self) -> None:
        self.assertTrue(
            _is_mbs_confirmation_text(
                "Reel processing\nOnce your reel finishes processing, it will be published and you will be notified."
            )
        )
        self.assertTrue(
            _is_mbs_confirmation_text("Reel scheduled\nYour reel is scheduled to publish on Nov 25, 2026")
        )
        self.assertTrue(_is_mbs_confirmation_text("Saved as draft"))
        self.assertTrue(_is_mbs_confirmation_text("Đã lên lịch"))
        self.assertTrue(_is_mbs_confirmation_text("Đang đăng thước phim"))
        # Step 3 pre-submit UI must not false-positive before Share/Schedule is clicked
        self.assertFalse(
            _is_mbs_confirmation_text(
                "Create reel\nYour video is safe to publish! No copyright issues were found.\nShare now\nSchedule\nSave as draft"
            )
        )


def _make_empty_loc() -> MagicMock:
    loc = MagicMock()
    loc.first = loc
    loc.last = loc
    loc.count = AsyncMock(return_value=0)
    loc.is_visible = AsyncMock(return_value=False)
    loc.wait_for = AsyncMock(return_value=None)
    loc.filter = MagicMock(return_value=loc)
    loc.locator = MagicMock(return_value=loc)
    return loc


class TikTokTuxEscalationTests(unittest.TestCase):
    def test_click_popover_item_instant_scroll_and_wrapper_fallback(self) -> None:
        async def _run() -> tuple[bool, str, str]:
            ctrl = HumanController("tiktok")
            ctrl.page = MagicMock()
            ctrl.motion = None

            loc = MagicMock()
            loc.wait_for = AsyncMock(return_value=None)
            loc.evaluate = AsyncMock(
                side_effect=[
                    True,
                    {"ok": False, "cx": 1.0, "cy": 1.0},
                    None,
                ]
            )
            ok = await _click_popover_item(ctrl, loc, "minute 30")
            scroll_js = loc.evaluate.call_args_list[0].args[0]
            fallback_js = loc.evaluate.call_args_list[2].args[0]
            return ok, scroll_js, fallback_js

        ok, scroll_js, fallback_js = asyncio.run(_run())
        self.assertTrue(ok)
        self.assertIn("scrollBehavior", scroll_js)
        self.assertIn("'overlay'", scroll_js)
        self.assertIn("closest(", fallback_js)
        self.assertIn("dispatchEvent", fallback_js)

    def test_tux_schedule_escalates_when_minute_stays_05(self) -> None:
        async def _run() -> tuple[bool, int]:
            ctrl = HumanController("tiktok")
            ctrl.pause = AsyncMock(return_value=None)
            ctrl.human_click = AsyncMock(return_value=None)
            ctrl.motion = None

            time_in = _make_empty_loc()
            # Sequential reads: after hour (07:05), after first minute tap (07:05 -> triggers Escalation 1),
            # after Escalation 1 wrapper click (07:30), and final TUX verification (07:30)
            time_in.input_value = AsyncMock(side_effect=["07:05", "07:05", "07:30", "07:30"])
            date_in = _make_empty_loc()
            date_in.is_visible = AsyncMock(return_value=True)
            date_in.input_value = AsyncMock(return_value="2026-11-26")

            tux_inputs = MagicMock()
            tux_inputs.count = AsyncMock(return_value=2)
            tux_inputs.nth = MagicMock(side_effect=lambda idx: time_in if idx == 0 else date_in)

            day_span = _make_empty_loc()
            day_span.count = AsyncMock(return_value=1)
            day_span.is_visible = AsyncMock(return_value=True)
            day_span.evaluate = AsyncMock(side_effect=[False, {"ok": False}, None])

            cal = _make_empty_loc()
            cal.filter = MagicMock(return_value=cal)
            cal.locator = MagicMock(return_value=day_span)

            hr_item = _make_empty_loc()
            hr_item.count = AsyncMock(return_value=1)
            hr_item.is_visible = AsyncMock(return_value=True)
            hr_item.evaluate = AsyncMock(side_effect=[True, {"ok": False}, None])

            mn_wrap = _make_empty_loc()
            mn_wrap.click = AsyncMock(return_value=None)

            mn_item = _make_empty_loc()
            mn_item.count = AsyncMock(return_value=1)
            mn_item.is_visible = AsyncMock(return_value=True)
            mn_item.evaluate = AsyncMock(side_effect=[True, {"ok": False}, None, True])
            mn_item.locator = MagicMock(return_value=mn_wrap)

            hr_col = _make_empty_loc()
            hr_col.count = AsyncMock(return_value=1)
            hr_col.nth = MagicMock(return_value=hr_item)
            hr_col.filter = MagicMock(return_value=hr_col)

            mn_col = _make_empty_loc()
            mn_col.count = AsyncMock(return_value=1)
            mn_col.nth = MagicMock(return_value=mn_item)
            mn_col.filter = MagicMock(return_value=mn_col)

            tp_any = _make_empty_loc()
            tp_any.count = AsyncMock(return_value=1)

            empty = _make_empty_loc()

            def _locator(sel: str) -> MagicMock:
                if "schedule_container" in sel and "TUXTextInputCore-input" in sel:
                    return tux_inputs
                if ".calendar-wrapper" in sel:
                    return cal
                if "tiktok-timepicker-left" in sel:
                    return hr_col
                if "tiktok-timepicker-right" in sel:
                    return mn_col
                if sel == "span.tiktok-timepicker-option-text":
                    return tp_any
                return empty

            page = MagicMock()
            page.locator = MagicMock(side_effect=_locator)
            page.get_by_role = MagicMock(return_value=empty)
            page.get_by_text = MagicMock(return_value=empty)
            page.keyboard = MagicMock()
            page.keyboard.press = AsyncMock(return_value=None)
            ctrl.page = page

            ok = await _apply_schedule(ctrl, datetime(2026, 11, 26, 7, 30))
            return ok, mn_wrap.click.await_count

        ok, wrap_clicks = asyncio.run(_run())
        self.assertTrue(ok)
        self.assertEqual(wrap_clicks, 1)


class YouTubeNextAdvanceTests(unittest.TestCase):
    def test_youtube_advance_to_visibility_skips_disabled_and_advances_4_clicks(self) -> None:
        async def _run() -> tuple[int, int]:
            ctrl = HumanController("youtube")
            ctrl.check_security_gate = AsyncMock(return_value=None)
            ctrl.safe_screenshot = AsyncMock(return_value="")

            progress = {"clicks": 0, "polls": 0}

            vis_item = _make_empty_loc()
            vis_item.is_visible = AsyncMock(side_effect=lambda: progress["clicks"] >= 4)
            vis_loc = _make_empty_loc()
            vis_loc.count = AsyncMock(return_value=1)
            vis_loc.nth = MagicMock(return_value=vis_item)

            nxt_host = _make_empty_loc()
            nxt_host.count = AsyncMock(return_value=1)
            nxt_host.get_attribute = AsyncMock(return_value=None)

            nxt_btn = _make_empty_loc()
            nxt_btn.count = AsyncMock(return_value=1)
            nxt_btn.is_visible = AsyncMock(return_value=True)

            def _is_disabled() -> bool:
                progress["polls"] += 1
                # First poll simulates Next temporarily disabled while validating step
                return progress["polls"] == 1

            nxt_btn.is_disabled = AsyncMock(side_effect=_is_disabled)
            nxt_btn.get_attribute = AsyncMock(return_value=None)
            nxt_btn.evaluate = AsyncMock(side_effect=lambda *a, **kw: progress.__setitem__("clicks", progress["clicks"] + 1))

            async def _human_click(loc, description="") -> None:
                progress["clicks"] += 1

            ctrl.human_click = AsyncMock(side_effect=_human_click)

            empty = _make_empty_loc()

            def _locator(sel: str) -> MagicMock:
                if "schedule-radio-button" in sel:
                    return vis_loc
                if sel == "ytcp-button#next-button button":
                    return nxt_btn
                if sel == "ytcp-button#next-button":
                    return nxt_host
                return empty

            page = MagicMock()
            page.locator = MagicMock(side_effect=_locator)
            page.evaluate = AsyncMock(return_value=False)
            ctrl.page = page

            with tempfile.TemporaryDirectory() as td:
                await _advance_to_visibility(ctrl, datetime(2026, 11, 26, 7, 30), Path(td) / "yt.png", timeout_s=10.0)
            return progress["clicks"], ctrl.safe_screenshot.await_count

        clicks, shot_calls = asyncio.run(_run())
        self.assertEqual(clicks, 4)
        self.assertEqual(shot_calls, 0)

    def test_youtube_advance_to_visibility_timeout_captures_screenshot(self) -> None:
        async def _run() -> tuple[bool, int]:
            ctrl = HumanController("youtube")
            ctrl.check_security_gate = AsyncMock(return_value=None)
            ctrl.safe_screenshot = AsyncMock(return_value="yt.png")

            empty = _make_empty_loc()
            page = MagicMock()
            page.locator = MagicMock(return_value=empty)
            page.evaluate = AsyncMock(return_value=False)
            ctrl.page = page

            raised = False
            with tempfile.TemporaryDirectory() as td:
                try:
                    await _advance_to_visibility(ctrl, datetime(2026, 11, 26, 7, 30), Path(td) / "yt.png", timeout_s=0.05)
                except RuntimeError:
                    raised = True
            return raised, ctrl.safe_screenshot.await_count

        raised, shot_calls = asyncio.run(_run())
        self.assertTrue(raised)
        self.assertEqual(shot_calls, 1)

    def test_youtube_open_schedule_section_falls_back_to_dom_click_when_clipped(self) -> None:
        async def _run() -> tuple[bool, int, int]:
            ctrl = HumanController("youtube")
            ctrl.human_click = AsyncMock(return_value=None)

            opened = {"done": False}

            dp_trigger = _make_empty_loc()
            dp_trigger.count = AsyncMock(side_effect=lambda: 1 if opened["done"] else 0)
            dp_trigger.is_visible = AsyncMock(side_effect=lambda: opened["done"])

            async def _wait_dp(state: str = "visible", timeout: int = 10000) -> None:
                if not opened["done"]:
                    raise TimeoutError("datepicker hidden")

            dp_trigger.wait_for = AsyncMock(side_effect=_wait_dp)

            sched_first = _make_empty_loc()
            sched_first.is_visible = AsyncMock(return_value=True)
            sched_first.evaluate = AsyncMock(return_value=None)

            sched_candidates = _make_empty_loc()
            sched_candidates.count = AsyncMock(return_value=1)
            sched_candidates.nth = MagicMock(return_value=sched_first)

            expand_loc = _make_empty_loc()
            expand_loc.count = AsyncMock(return_value=1)
            expand_item = _make_empty_loc()
            expand_item.is_visible = AsyncMock(return_value=True)

            async def _dom_expand(*args, **kwargs) -> None:
                opened["done"] = True

            expand_item.evaluate = AsyncMock(side_effect=_dom_expand)
            expand_loc.nth = MagicMock(return_value=expand_item)

            empty = _make_empty_loc()

            def _locator(sel: str) -> MagicMock:
                if sel == "#datepicker-trigger":
                    return dp_trigger
                if "tp-yt-paper-radio-button#schedule-radio-button" in sel and "," in sel:
                    return sched_candidates
                if sel == "#second-container-expand-button":
                    return expand_loc
                return empty

            page = MagicMock()
            page.locator = MagicMock(side_effect=_locator)
            page.evaluate = AsyncMock(return_value=False)
            ctrl.page = page

            res = await _open_schedule_section(ctrl, page)
            return res is dp_trigger, ctrl.human_click.await_count, expand_item.evaluate.await_count

        ok, motion_clicks, dom_clicks = asyncio.run(_run())
        self.assertTrue(ok)
        self.assertEqual(motion_clicks, 1)
        self.assertEqual(dom_clicks, 1)

    def test_human_scroll_into_view_centers_nested_overflow_clipped_element(self) -> None:
        async def _run() -> int:
            ctrl = HumanController("youtube")
            ctrl.pause = AsyncMock(return_value=None)
            page = MagicMock()
            page.evaluate = AsyncMock(return_value={"w": 1920, "h": 1029})
            ctrl.page = page

            loc = MagicMock()
            # bounding_box sits at y=860 (< 1029 - 60 = 969) so vh-check alone wouldn't scroll!
            loc.bounding_box = AsyncMock(return_value={"x": 400, "y": 860, "width": 200, "height": 40})
            loc.evaluate = AsyncMock(side_effect=[True, None])  # clipped=True inside modal, then scrollIntoView
            await ctrl.human_scroll_into_view(loc)
            return loc.evaluate.await_count

        eval_calls = asyncio.run(_run())
        self.assertEqual(eval_calls, 2)

    def test_youtube_advance_to_visibility_stops_on_daily_upload_limit(self) -> None:
        from core.human_controller import SecurityGateError

        async def _run() -> tuple[bool, int]:
            ctrl = HumanController("youtube")
            ctrl.check_security_gate = AsyncMock(return_value=None)
            ctrl.safe_screenshot = AsyncMock(return_value="yt_limit.png")

            empty = _make_empty_loc()
            page = MagicMock()
            page.locator = MagicMock(return_value=empty)
            page.evaluate = AsyncMock(return_value=True)
            ctrl.page = page

            hit = False
            with tempfile.TemporaryDirectory() as td:
                try:
                    await _advance_to_visibility(ctrl, datetime(2026, 11, 26, 19, 30), Path(td) / "yt.png", timeout_s=5.0)
                except SecurityGateError as exc:
                    hit = "Daily upload limit reached" in str(exc)
            return hit, ctrl.safe_screenshot.await_count

        hit, shots = asyncio.run(_run())
        self.assertTrue(hit)
        self.assertEqual(shots, 1)


class HumanControllerCloseTests(unittest.TestCase):
    def test_human_controller_close_closes_tab_and_mutes_when_multiple_pages(self) -> None:
        async def _run() -> tuple[int, int, bool]:
            ctrl = HumanController("facebook")
            motion = MagicMock()
            motion.destroy_pointer = AsyncMock(return_value=None)
            motion.detach = AsyncMock(return_value=None)
            ctrl.motion = motion
            ctrl._pointer_ready = True

            ctx = MagicMock()
            page = MagicMock()
            other_page = MagicMock()
            ctx.pages = [other_page, page]
            page.context = ctx
            page.is_closed = MagicMock(return_value=False)
            page.evaluate = AsyncMock(return_value=None)
            page.close = AsyncMock(return_value=None)
            ctrl.page = page

            await ctrl.close()
            return page.evaluate.await_count, page.close.await_count, ctrl.page is None

        eval_cnt, close_cnt, page_cleared = asyncio.run(_run())
        self.assertEqual(eval_cnt, 1)
        self.assertEqual(close_cnt, 1)
        self.assertTrue(page_cleared)

    def test_human_controller_close_keeps_tab_when_preview_or_security_gate_or_last_tab(self) -> None:
        async def _run() -> tuple[int, int, int]:
            async def _run_case(keep_open: bool, page_count: int) -> int:
                ctrl = HumanController("tiktok")
                ctx = MagicMock()
                page = MagicMock()
                ctx.pages = [page] if page_count == 1 else [MagicMock(), page]
                page.context = ctx
                page.is_closed = MagicMock(return_value=False)
                page.evaluate = AsyncMock(return_value=None)
                page.close = AsyncMock(return_value=None)
                ctrl.page = page
                ctrl.keep_page_open = keep_open
                await ctrl.close()
                return page.close.await_count

            preview_closes = await _run_case(keep_open=True, page_count=2)
            last_tab_closes = await _run_case(keep_open=False, page_count=1)
            return preview_closes, last_tab_closes, 0

        preview_closes, last_tab_closes, _ = asyncio.run(_run())
        self.assertEqual(preview_closes, 0)
        self.assertEqual(last_tab_closes, 0)

    def test_human_controller_attach_installs_media_and_webaudio_mute_script(self) -> None:
        async def _run() -> tuple[str, bool]:
            ctrl = HumanController("tiktok")
            page = MagicMock()
            page.add_init_script = AsyncMock(return_value=None)
            page.evaluate = AsyncMock(return_value=0)
            cdp = MagicMock()
            cdp.send = AsyncMock(return_value={})
            cdp.detach = AsyncMock(return_value=None)
            ctx = MagicMock()
            ctx.new_cdp_session = AsyncMock(return_value=cdp)
            page.context = ctx

            await ctrl.attach(page)
            script = page.add_init_script.call_args.args[0]
            return script, page.add_init_script.await_count == 1

        script, called = asyncio.run(_run())
        self.assertTrue(called)
        self.assertIn("muted = true", script)
        self.assertIn("AudioNode.prototype", script)
        self.assertIn("OfflineAudioContext", script)
        self.assertIn("createGain", script)

    def test_motion_call_timeout_triggers_insert_text_fallback(self) -> None:
        from core.motion import Motion

        async def _run() -> tuple[bool, list[str]]:
            ctrl = HumanController("facebook")
            never = asyncio.Event()

            async def _hang(*args, **kwargs):
                await never.wait()

            cdp = MagicMock()
            cdp.send = AsyncMock(side_effect=_hang)
            motion = Motion(cdp)
            ctrl.motion = motion

            orig_call = motion._call

            async def _short_call(method: str, params=None, timeout: float = 0.05):
                return await orig_call(method, params, timeout=0.05)

            motion._call = _short_call  # type: ignore[method-assign]

            inserted: list[str] = []
            page = MagicMock()
            page.keyboard = MagicMock()
            page.keyboard.insert_text = AsyncMock(side_effect=lambda txt: inserted.append(txt))
            ctrl.page = page

            await ctrl._enter_bmp_chunk("HaiThuCung")
            return True, inserted

        ok, inserted = asyncio.run(_run())
        self.assertTrue(ok)
        self.assertEqual(inserted, ["HaiThuCung"])

    def test_mbs_attach_video_and_caption_uses_fast_insert_text_without_motion_enter_text(self) -> None:
        async def _run() -> tuple[list[str], list[str], int]:
            ctrl = HumanController("facebook")
            motion = MagicMock()
            motion.enter_text = AsyncMock(return_value=None)
            ctrl.motion = motion

            f_in = MagicMock()
            f_in.count = AsyncMock(return_value=1)
            ctrl.human_upload_file = AsyncMock(return_value=None)  # type: ignore[method-assign]

            caption_box = MagicMock()
            caption_box.evaluate = AsyncMock(return_value=None)
            ctrl.smart_locate = AsyncMock(return_value=caption_box)  # type: ignore[method-assign]

            inserted: list[str] = []
            pressed: list[str] = []
            page = MagicMock()
            page.locator = MagicMock(return_value=f_in)
            page.keyboard = MagicMock()
            page.keyboard.insert_text = AsyncMock(side_effect=lambda txt: inserted.append(txt))
            page.keyboard.press = AsyncMock(side_effect=lambda key: pressed.append(key))
            ctrl.page = page

            await attach_video_and_caption(ctrl, Path("video.mp4"), "Line 1\nLine 2 #tag")
            return inserted, pressed, motion.enter_text.await_count

        inserted, pressed, enter_calls = asyncio.run(_run())
        self.assertEqual(inserted, ["Line 1", "Line 2 #tag"])
        self.assertIn("Enter", pressed)
        self.assertIn("Escape", pressed)
        self.assertEqual(enter_calls, 0)

    def test_enter_bmp_chunk_skips_duplicate_insert_when_motion_committed_before_timeout(self) -> None:
        from core.motion import Motion

        async def _run() -> list[str]:
            ctrl = HumanController("facebook")
            never = asyncio.Event()

            async def _hang(*args, **kwargs):
                await never.wait()

            cdp = MagicMock()
            cdp.send = AsyncMock(side_effect=_hang)
            motion = Motion(cdp)
            ctrl.motion = motion

            orig_call = motion._call

            async def _short_call(method: str, params=None, timeout: float = 0.05):
                return await orig_call(method, params, timeout=0.05)

            motion._call = _short_call  # type: ignore[method-assign]

            loc = MagicMock()
            loc.evaluate = AsyncMock(side_effect=["", "HaiThuCung"])

            inserted: list[str] = []
            page = MagicMock()
            page.keyboard = MagicMock()
            page.keyboard.insert_text = AsyncMock(side_effect=lambda txt: inserted.append(txt))
            ctrl.page = page

            await ctrl._enter_bmp_chunk("HaiThuCung", locator=loc)
            return inserted

        inserted = asyncio.run(_run())
        self.assertEqual(inserted, [])

    def test_find_mbs_footer_next_ignores_thumbnail_carousel_arrow(self) -> None:
        async def _run() -> bool:
            carousel_next = MagicMock()
            carousel_next.is_visible = AsyncMock(return_value=True)
            carousel_next.bounding_box = AsyncMock(return_value={"x": 331, "y": 302, "width": 40, "height": 36})

            footer_next = MagicMock()
            footer_next.is_visible = AsyncMock(return_value=True)
            footer_next.bounding_box = AsyncMock(return_value={"x": 1060, "y": 565, "width": 63, "height": 36})

            btns = MagicMock()
            btns.count = AsyncMock(return_value=2)
            btns.nth = MagicMock(side_effect=lambda i: carousel_next if i == 0 else footer_next)

            btn_group = MagicMock()
            btn_group.filter = MagicMock(return_value=btns)
            page = MagicMock()
            page.locator = MagicMock(return_value=btn_group)

            chosen = await _find_mbs_footer_next(page)
            return chosen is footer_next

        self.assertTrue(asyncio.run(_run()))

    def test_advance_mbs_steps_clicks_footer_next_and_reaches_share_ignoring_carousel(self) -> None:
        async def _run() -> tuple[int, int]:
            ctrl = HumanController("facebook")
            ctrl.check_security_gate = AsyncMock(return_value=None)  # type: ignore[method-assign]

            state = {"polls": 0, "reached_share": False}

            carousel_next = MagicMock()
            carousel_next.is_visible = AsyncMock(return_value=True)
            carousel_next.bounding_box = AsyncMock(return_value={"x": 331, "y": 302, "width": 40, "height": 36})
            carousel_next.get_attribute = AsyncMock(return_value=None)
            carousel_next.is_disabled = AsyncMock(return_value=False)
            carousel_next.evaluate = AsyncMock(return_value=None)

            footer_next = MagicMock()
            footer_next.is_visible = AsyncMock(return_value=True)
            footer_next.bounding_box = AsyncMock(return_value={"x": 1060, "y": 565, "width": 63, "height": 36})

            async def _footer_aria_dis(attr: str) -> str | None:
                state["polls"] += 1
                return "true" if state["polls"] == 1 else None

            async def _footer_dis() -> bool:
                return state["polls"] == 1

            async def _footer_eval(js: str) -> None:
                state["reached_share"] = True

            footer_next.get_attribute = AsyncMock(side_effect=_footer_aria_dis)
            footer_next.is_disabled = AsyncMock(side_effect=_footer_dis)
            footer_next.evaluate = AsyncMock(side_effect=_footer_eval)

            nxt_btns = MagicMock()
            nxt_btns.count = AsyncMock(return_value=2)
            nxt_btns.nth = MagicMock(side_effect=lambda i: carousel_next if i == 0 else footer_next)

            step3_item = MagicMock()
            step3_item.is_visible = AsyncMock(side_effect=lambda: state["reached_share"])
            step3_btns = MagicMock()
            step3_btns.count = AsyncMock(side_effect=lambda: 1 if state["reached_share"] else 0)
            step3_btns.first = step3_item
            step3_btns.nth = MagicMock(return_value=step3_item)

            base_loc = MagicMock()
            base_loc.filter = MagicMock(
                side_effect=lambda has_text=None: step3_btns
                if (has_text and "Lên lịch" in getattr(has_text, "pattern", ""))
                else nxt_btns
            )

            page = MagicMock()
            page.locator = MagicMock(return_value=base_loc)
            ctrl.page = page

            await advance_mbs_steps(ctrl, "facebook", "video.mp4", Path("unused.png"))
            return carousel_next.evaluate.await_count, footer_next.evaluate.await_count

        carousel_clicks, footer_clicks = asyncio.run(_run())
        self.assertEqual(carousel_clicks, 0)
        self.assertGreaterEqual(footer_clicks, 1)


if __name__ == "__main__":
    unittest.main()
