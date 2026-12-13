"""Shared Meta Business Suite async Playwright helpers for Facebook & Instagram Reels."""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime
from pathlib import Path
import re
import time
from typing import Any, Optional

from core.human_controller import HumanController, SecurityGateError

MBS_ROOT = "https://business.facebook.com/latest"
META_LOGIN_MARKERS = (
    "facebook.com/login",
    "/checkpoint",
    "/two_step_verification",
    "/challenge",
)


def _verify_mbs_schedule_readback(
    dt: datetime,
    picked: dict[str, Any],
    has_mer: bool,
    target_hour: Optional[int] = None,
    target_ampm: Optional[str] = None,
) -> bool:
    """Verify date, hour, minute, and optional AM/PM meridiem read back from MBS controls."""
    if target_hour is None:
        target_hour = (dt.hour % 12 or 12) if has_mer else dt.hour
    if target_ampm is None:
        target_ampm = "AM" if dt.hour < 12 else "PM"

    date_val = str(picked.get("dateVal") or "")
    d_ok = bool(re.search(rf"\b0?{dt.day}\b", date_val))
    m_ok = (str(dt.month) in date_val) or (dt.strftime("%b").lower() in date_val.lower())
    y_ok = str(dt.year) in date_val

    time_block = str(picked.get("timeBlock") or "")
    hr_str = (str(picked.get("hrVal") or "") or time_block).strip()
    mn_str = (str(picked.get("mnVal") or "") or time_block).strip()
    mer_str = f"{picked.get('merVal') or ''} {time_block}".strip()

    hr_ok = bool(re.search(rf"\b0?{dt.hour}\b", hr_str)) or (
        has_mer and bool(re.search(rf"\b0?{target_hour}\b", hr_str))
    )
    mn_ok = bool(re.search(rf"\b0?{dt.minute}\b", mn_str))
    mer_ok = (not has_mer) or bool(re.search(rf"\b{re.escape(target_ampm)}\b", mer_str, re.I))
    return bool(d_ok and m_ok and y_ok and hr_ok and mn_ok and mer_ok)


async def safe_click(loc: Any) -> None:
    """Scroll element into view and DOM-click so nested MBS modals never fail bounds checks."""
    await loc.evaluate("el => { el.scrollIntoView({block:'center', inline:'center'}); el.click(); }")


async def shot(page: Any, path: Path) -> str:
    """Bring tab to front and capture screenshot safely without stalling on font/video compositing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        await asyncio.wait_for(page.bring_to_front(), timeout=5.0)
    except Exception:
        pass
    try:
        await page.screenshot(path=str(path), timeout=10000)
        return str(path)
    except Exception:
        cdp = None
        try:
            cdp = await page.context.new_cdp_session(page)
            res = await asyncio.wait_for(
                cdp.send("Page.captureScreenshot", {"format": "png", "fromSurface": True}),
                timeout=6.0,
            )
            data = res.get("data") if isinstance(res, dict) else None
            if data:
                path.write_bytes(base64.b64decode(data))
                return str(path)
        except Exception:
            pass
        finally:
            if cdp is not None:
                try:
                    await cdp.detach()
                except Exception:
                    pass
    return ""


async def dismiss_popups(ctrl: HumanController) -> None:
    """Dismiss harmless Meta Business Suite announcement/onboarding tooltips."""
    page = ctrl.page
    for _ in range(3):
        clicked = False
        for txt in ("Đóng", "Close", "Bỏ qua", "Skip", "Got it", "Đã hiểu"):
            btn = (
                page.locator("[role='dialog'] [role='button'], [role='dialog'] button")
                .filter(has_text=re.compile(rf"^{re.escape(txt)}\s*\u200b?$", re.I))
                .first
            )
            if await btn.count() > 0 and await btn.is_visible():
                await safe_click(btn)
                await asyncio.sleep(0.7)
                clicked = True
                break
        if not clicked:
            break


async def resolve_page_id(
    ctrl: HumanController,
    requested_page_id: Optional[str] = None,
) -> Optional[str]:
    """Resolve Meta Business Suite asset_id without falling back to personal profile Reels."""
    if requested_page_id and str(requested_page_id).strip():
        return str(requested_page_id).strip()
    page = ctrl.page
    await page.goto(f"{MBS_ROOT}/home", wait_until="domcontentloaded", timeout=45000)
    for _ in range(20):
        m = re.search(r"[?&]asset_id=(\d+)", page.url)
        if m:
            return m.group(1)
        if await ctrl.check_security_gate(extra_login_markers=META_LOGIN_MARKERS):
            return None
        await asyncio.sleep(0.5)
    return None


async def _fill_mbs_caption(ctrl: HumanController, caption_box: Any, text: str) -> None:
    """Focus Meta Business Suite Lexical caption box and insert text cleanly without Motion keystroke stalls."""
    page = ctrl.page
    await caption_box.evaluate("el => { el.scrollIntoView({block:'center', inline:'center'}); el.click(); el.focus(); }")
    await asyncio.sleep(0.25)
    await page.keyboard.press("Control+A")
    await asyncio.sleep(0.08)
    await page.keyboard.press("Backspace")
    await asyncio.sleep(0.15)

    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if line:
            await page.keyboard.insert_text(line)
        if idx < len(lines) - 1:
            await page.keyboard.press("Enter")
            await asyncio.sleep(0.06)

    ctrl.log(f"MBS caption inserted ({len(text)} chars)")
    try:
        await caption_box.evaluate("el => el.dispatchEvent(new Event('input', { bubbles: true, composed: true }))")
    except Exception:
        pass
    try:
        await page.keyboard.press("Escape")
        await asyncio.sleep(0.2)
    except Exception:
        pass


async def attach_video_and_caption(
    ctrl: HumanController,
    video_path: Path,
    caption: str,
    max_len: int = 2200,
) -> None:
    """Upload Reels video via direct CDP input[type='file'] (or file chooser fallback) and fill MBS caption."""
    page = ctrl.page
    f_in = page.locator("input[type='file'][accept*='video'], input[type='file']")
    add_vid_selectors = [
        "[role='button']:has-text('Thêm video')",
        "[role='button']:has-text('Add video')",
        "button:has-text('Thêm video')",
        "button:has-text('Add video')",
        "[role='button']:has-text('Upload video')",
    ]
    for _ in range(12):
        if await f_in.count() > 0:
            break
        add_btn = page.locator("[role='button'], button").filter(has_text=re.compile(r"Thêm video|Add video|Upload video", re.I)).first
        if await add_btn.count() > 0 and await add_btn.is_visible():
            break
        await asyncio.sleep(0.5)

    add_vid = page.locator(", ".join(add_vid_selectors)).first
    if await f_in.count() > 0:
        await ctrl.human_upload_file(f_in, video_path, fallback_button_locator=add_vid)
    else:
        add_btn = await ctrl.smart_locate(
            "mbs_add_video",
            add_vid_selectors,
            "Button to add or upload a video file in Meta Business Suite Reels composer",
            timeout=15000,
        )
        ctrl.log(f"Đang nạp video qua nút Thêm video: {video_path.name}")
        if not await ctrl.upload_via_cdp_file_chooser(lambda: safe_click(add_btn), video_path):
            async with page.expect_file_chooser(timeout=15000) as fc_info:
                await safe_click(add_btn)
            fc = await fc_info.value
            await fc.set_files(str(video_path), timeout=180000)

    caption_box = await ctrl.smart_locate(
        "mbs_caption_box",
        [
            "div[role='textbox']",
            "div[contenteditable='true'][role='textbox']",
            "div[aria-label*='mô tả' i]",
            "div[aria-label*='caption' i]",
            "div[aria-label*='describe' i]",
            "div[contenteditable='true']",
        ],
        "Caption or description textbox for the Facebook/Instagram Reel",
        timeout=25000,
    )
    trimmed = (caption or "")[:max_len]
    await _fill_mbs_caption(ctrl, caption_box, trimmed)


async def _find_mbs_footer_next(page: Any) -> Any | None:
    """Locate the bottom-right footer Next/Tiếp button, ignoring small thumbnail carousel Next arrows."""
    btns = page.locator("[role='button'], button").filter(
        has_text=re.compile(r"^Tiếp\s*\u200b?$|^Next\s*\u200b?$", re.I)
    )
    cnt = await btns.count()
    best_cand: Any | None = None
    best_score: tuple[int, float, float, int] | None = None
    for i in range(cnt):
        cand = btns.nth(i)
        try:
            if not await cand.is_visible():
                continue
        except Exception:
            continue
        box: dict[str, Any] | None = None
        try:
            box = await cand.bounding_box()
        except Exception:
            box = None
        w = float(box.get("width") or 0.0) if isinstance(box, dict) else 0.0
        x = float(box.get("x") or 0.0) if isinstance(box, dict) else 0.0
        y = float(box.get("y") or 0.0) if isinstance(box, dict) else 0.0
        score = (1 if w >= 48.0 else 0, x, y, i)
        if best_score is None or score > best_score:
            best_score = score
            best_cand = cand
    return best_cand


async def _is_button_disabled(btn: Any) -> bool:
    """Return True if a button/role=button is disabled via aria-disabled or native disabled."""
    try:
        if (await btn.get_attribute("aria-disabled")) == "true":
            return True
    except Exception:
        pass
    try:
        return bool(await btn.is_disabled())
    except Exception:
        return False


async def advance_mbs_steps(
    ctrl: HumanController,
    platform: str,
    video_name: str,
    shot_path: Path,
) -> None:
    """Wait for MBS upload completion and click through Create -> Edit -> Share step reliably."""
    page = ctrl.page
    ctrl.log("Đang chờ Meta Business Suite tải lên xong video Reels...")
    step3_marker = page.locator("[role='button'], button, [role='radio']").filter(
        has_text=re.compile(
            r"^Lên lịch\s*\u200b?$|^Schedule\s*\u200b?$|^Chia sẻ ngay\s*\u200b?$|^Share now\s*\u200b?$",
            re.I,
        )
    )

    ready = False
    start_ts = time.time()
    deadline = start_ts + 360
    last_progress_log = start_ts
    while time.time() < deadline:
        blocked = None
        try:
            blocked = await asyncio.wait_for(
                ctrl.check_security_gate(shot_path, extra_login_markers=META_LOGIN_MARKERS),
                timeout=15.0,
            )
        except asyncio.TimeoutError:
            blocked = None
        if blocked:
            raise SecurityGateError(platform, blocked, str(shot_path))
        if await step3_marker.count() > 0 and await step3_marker.first.is_visible():
            ready = True
            break
        footer_nxt = await _find_mbs_footer_next(page)
        if footer_nxt is not None and not await _is_button_disabled(footer_nxt):
            ready = True
            break
        if time.time() - last_progress_log >= 20.0:
            pct = ""
            try:
                pct = str(
                    await asyncio.wait_for(
                        page.evaluate("() => (document.body?.innerText || '').match(/\\d+%/)?.[0] || ''"),
                        timeout=5.0,
                    )
                    or ""
                )
            except Exception:
                pct = ""
            ctrl.log(f"MBS upload progress: {pct or 'waiting'} ({int(time.time() - start_ts)}s)")
            last_progress_log = time.time()
        await asyncio.sleep(2.0)

    if not ready:
        await shot(page, shot_path)
        raise RuntimeError(f"Quá thời gian chờ Meta Business Suite xử lý {video_name}.")

    reached_step3 = False
    step_deadline = time.time() + 60
    while time.time() < step_deadline:
        blocked = None
        try:
            blocked = await asyncio.wait_for(
                ctrl.check_security_gate(shot_path, extra_login_markers=META_LOGIN_MARKERS),
                timeout=15.0,
            )
        except asyncio.TimeoutError:
            blocked = None
        if blocked:
            raise SecurityGateError(platform, blocked, str(shot_path))
        cnt3 = await step3_marker.count()
        for i in range(cnt3):
            if await step3_marker.nth(i).is_visible():
                reached_step3 = True
                break
        if reached_step3:
            break
        footer_nxt = await _find_mbs_footer_next(page)
        if footer_nxt is not None and not await _is_button_disabled(footer_nxt):
            ctrl.log("MBS clicked footer Next -> advancing step")
            await safe_click(footer_nxt)
            await asyncio.sleep(3.0)
            continue
        await asyncio.sleep(1.5)

    if not reached_step3:
        await shot(page, shot_path)
        raise RuntimeError(f"Meta Business Suite chưa chuyển sang bước Chia sẻ / Lên lịch cho {video_name}.")


async def set_mbs_schedule(ctrl: HumanController, dt: datetime, shot_path: Path) -> None:
    """Select 'Lên lịch'/'Schedule', pick Date in MBS calendar grid & set 24h or 12h AM/PM time."""
    page = ctrl.page
    sched_exact = (
        page.locator("[role='button'], button")
        .filter(has_text=re.compile(r"^Lên lịch\s*\u200b?$|^Schedule\s*\u200b?$", re.I))
        .first
    )
    if await sched_exact.count() > 0 and await sched_exact.is_visible():
        sched_tab = sched_exact
    else:
        sched_tab = await ctrl.smart_locate(
            "mbs_schedule_tab",
            [
                "[role='button']:has-text('Lên lịch')",
                "[role='button']:has-text('Schedule')",
                "button:has-text('Schedule')",
                "button:has-text('Lên lịch')",
                "[role='radio']:has-text('Schedule')",
                "[role='radio']:has-text('Lên lịch')",
            ],
            "Schedule option button (Lên lịch / Schedule) to pick future publish date/time",
            timeout=15000,
        )
    try:
        await ctrl.human_click(sched_tab, description="MBS Schedule tab")
    except Exception:
        await safe_click(sched_tab)
    await asyncio.sleep(1.2)

    date_in = await ctrl.smart_locate(
        "mbs_date_input",
        [
            "input[placeholder*='dd/mm' i]",
            "input[placeholder*='mm/dd' i]",
            "input[placeholder*='yyyy' i]",
            "input[aria-label*='Date' i]",
            "input[aria-label*='Ngày' i]",
        ],
        "Date text input for scheduled publish date in Meta Business Suite",
        timeout=12000,
    )
    try:
        await ctrl.human_click(date_in, description="MBS Date input")
    except Exception:
        await safe_click(date_in)
    await asyncio.sleep(0.8)

    now_dt = datetime.now()
    month_diff = (dt.year - now_dt.year) * 12 + (dt.month - now_dt.month)
    for _ in range(max(0, month_diff)):
        nxt_m = page.locator(
            "[role='button'][aria-label*='sau' i], [role='button'][aria-label*='Next' i], "
            "button[aria-label*='Next' i], [role='button'][aria-label*='Tháng sau' i]"
        ).last
        if await nxt_m.count() > 0 and await nxt_m.is_visible():
            await safe_click(nxt_m)
            await asyncio.sleep(0.45)

    date_picked = False
    for fmt in (f"{dt.day} {dt:%B} {dt.year}", f"{dt:%B} {dt.day}, {dt.year}"):
        day_btn = page.locator(f"[role='button'][aria-label*='{fmt}' i]").first
        if await day_btn.count() > 0 and await day_btn.is_visible():
            await safe_click(day_btn)
            date_picked = True
            break
    if not date_picked:
        day_cell = (
            page.locator("[role='grid'] [role='button']:not([aria-disabled='true']), [role='gridcell']:not([aria-disabled='true'])")
            .filter(has_text=re.compile(rf"^{dt.day}$"))
            .first
        )
        await day_cell.wait_for(state="visible", timeout=8000)
        await safe_click(day_cell)
    await asyncio.sleep(0.8)

    hr_in = await ctrl.smart_locate(
        "mbs_hour_input",
        [
            "[role='spinbutton'][aria-label*='giờ' i]",
            "[role='spinbutton'][aria-label*='hour' i]",
            "input[aria-label*='giờ' i]",
            "input[aria-label*='hour' i]",
        ],
        "Hour spinbutton input for scheduled time",
        timeout=10000,
    )
    min_in = await ctrl.smart_locate(
        "mbs_minute_input",
        [
            "[role='spinbutton'][aria-label*='phút' i]",
            "[role='spinbutton'][aria-label*='minute' i]",
            "input[aria-label*='phút' i]",
            "input[aria-label*='minute' i]",
        ],
        "Minute spinbutton input for scheduled time",
        timeout=10000,
    )
    mer_in = page.locator(
        "[role='spinbutton'][aria-label*='meridiem' i], [role='spinbutton'][aria-label*='AM' i], "
        "[role='spinbutton'][aria-label*='PM' i], input[aria-label*='meridiem' i], "
        "[role='spinbutton'][aria-label*='buổi' i]"
    ).first
    has_mer = await mer_in.count() > 0 and await mer_in.is_visible()
    if not has_mer:
        # Also inspect ancestors up to 5 levels around hour input in case MBS uses 12h without 'meridiem' aria-label
        has_mer = bool(
            await page.evaluate(
                """() => {
                    const hr = document.querySelector("[role='spinbutton'][aria-label*='giờ' i], [role='spinbutton'][aria-label*='hour' i]");
                    if (!hr) return false;
                    let el = hr.parentElement;
                    for (let i = 0; i < 5 && el; i++, el = el.parentElement) {
                        const txt = (el.innerText || '').trim();
                        if (/\\b(AM|PM)\\b/i.test(txt) && txt.length < 160) return true;
                    }
                    return false;
                }"""
            )
        )

    target_hour = (dt.hour % 12 or 12) if has_mer else dt.hour
    target_ampm = "AM" if dt.hour < 12 else "PM"

    for loc, val in ((hr_in, f"{target_hour:02d}"), (min_in, f"{dt.minute:02d}")):
        try:
            await loc.click(timeout=4000)
        except Exception:
            await safe_click(loc)
        await asyncio.sleep(0.15)
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Backspace")
        await page.keyboard.type(val, delay=35)
        await asyncio.sleep(0.25)

    if await mer_in.count() > 0 and await mer_in.is_visible():
        try:
            await mer_in.click(timeout=3000)
        except Exception:
            await safe_click(mer_in)
        await asyncio.sleep(0.15)
        await page.keyboard.type("A" if target_ampm == "AM" else "P", delay=40)
        await asyncio.sleep(0.2)
        try:
            cur_mer = str(
                await mer_in.evaluate(
                    "el => (el.value || el.getAttribute('aria-valuetext') || el.getAttribute('aria-valuenow') || el.innerText || '').trim()"
                )
                or ""
            )
        except Exception:
            cur_mer = ""
        if target_ampm.lower() not in cur_mer.lower():
            await page.keyboard.press("ArrowUp")
            await asyncio.sleep(0.2)

    await page.keyboard.press("Tab")
    await asyncio.sleep(0.7)

    picked = await page.evaluate(
        """() => {
            const dIn = document.querySelector("input[placeholder*='dd/mm' i], input[placeholder*='mm/dd' i], input[placeholder*='yyyy' i], input[aria-label*='Date' i], input[aria-label*='Ngày' i]");
            const hr = document.querySelector("[role='spinbutton'][aria-label*='giờ' i], [role='spinbutton'][aria-label*='hour' i]");
            const mn = document.querySelector("[role='spinbutton'][aria-label*='phút' i], [role='spinbutton'][aria-label*='minute' i]");
            const mer = document.querySelector("[role='spinbutton'][aria-label*='meridiem' i], [role='spinbutton'][aria-label*='AM' i], [role='spinbutton'][aria-label*='PM' i], input[aria-label*='meridiem' i], [role='spinbutton'][aria-label*='buổi' i]");
            const getVal = el => el ? (el.value || el.getAttribute('aria-valuetext') || el.getAttribute('aria-valuenow') || el.innerText || el.parentElement?.innerText || '') : '';
            let timeBlock = '';
            if (hr) {
                let el = hr.parentElement;
                for (let i = 0; i < 5 && el; i++, el = el.parentElement) {
                    const txt = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                    if (txt && txt.length < 160) {
                        timeBlock = txt;
                        if (/\\b(AM|PM)\\b/i.test(txt)) break;
                    }
                }
            }
            return {
                dateVal: dIn ? dIn.value : '',
                hrVal: getVal(hr).trim(),
                mnVal: getVal(mn).trim(),
                merVal: getVal(mer).trim(),
                timeBlock
            };
        }"""
    )
    ctrl.log(f"MBS Schedule readback -> {picked} (target {dt:%Y-%m-%d %H:%M})")

    if not _verify_mbs_schedule_readback(dt, picked, has_mer, target_hour, target_ampm):
        await shot(page, shot_path)
        raise RuntimeError(
            f"Xác minh lịch Meta Business Suite thất bại: nhận được {picked}, mong đợi {dt:%Y-%m-%d %H:%M}"
        )


async def select_mbs_mode_and_wait_checks(
    ctrl: HumanController,
    mode: str,
    schedule_dt: Optional[datetime],
    shot_path: Path,
) -> str:
    """Configure Step 3 Schedule / Draft / Share now, wait for audio check, return submit button regex."""
    page = ctrl.page
    if schedule_dt:
        await set_mbs_schedule(ctrl, schedule_dt, shot_path)
        submit_rx = r"^Lên lịch\s*\u200b?$|^Schedule\s*\u200b?$"
    elif mode == "draft":
        draft_exact = (
            page.locator("[role='button'], button")
            .filter(has_text=re.compile(r"^Lưu làm bản nháp\s*\u200b?$|^Save as draft\s*\u200b?$", re.I))
            .first
        )
        if await draft_exact.count() > 0 and await draft_exact.is_visible():
            tab = draft_exact
        else:
            tab = await ctrl.smart_locate(
                "mbs_draft_tab",
                ["[role='button']:has-text('Lưu làm bản nháp')", "[role='button']:has-text('Save as draft')"],
                "Save as draft button (Lưu làm bản nháp / Save as draft) on Step 3",
                timeout=15000,
            )
        await safe_click(tab)
        await asyncio.sleep(1.0)
        submit_rx = r"^Lưu\s*\u200b?$|^Save\s*\u200b?$|^Lưu làm bản nháp$|^Save as draft$"
    else:
        tab = (
            page.locator("[role='button']")
            .filter(has_text=re.compile(r"^Chia sẻ ngay$|^Share now$", re.I))
            .first
        )
        if await tab.count() > 0 and await tab.is_visible():
            await safe_click(tab)
            await asyncio.sleep(1.0)
        submit_rx = r"^Chia sẻ\s*\u200b?$|^Share\s*\u200b?$"

    for _ in range(8):
        still_checking = await page.evaluate(
            """() => {
                const t = (document.body?.innerText || '').toLowerCase();
                return t.includes('vui lòng chờ kết quả') || t.includes('checking your video');
            }"""
        )
        if not still_checking:
            break
        await asyncio.sleep(2.0)

    return submit_rx


_MBS_CONFIRM_MARKERS = (
    "đã lên lịch",
    "scheduled",
    "đang đăng",
    "đã chia sẻ",
    "đã lưu",
    "đang xử lý thước phim",
    "sẽ được đăng",
    "đã đăng thước phim",
    "reel processing",
    "once your reel finishes processing",
    "it will be published",
    "your reel is being published",
    "your reel has been shared",
    "reel published",
    "saved as draft",
    "draft saved",
    "your reel was saved",
)


def _is_mbs_confirmation_text(body_text: str) -> bool:
    """Return True when MBS post-submit page text contains a Vietnamese or English confirmation."""
    low = (body_text or "").lower()
    return any(marker in low for marker in _MBS_CONFIRM_MARKERS)


async def confirm_mbs_submission(
    ctrl: HumanController,
    platform: str,
    video_name: str,
    submit_rx: str,
    shot_path: Path,
) -> None:
    """Click final MBS submit button and wait for URL redirect or confirmation toast."""
    page = ctrl.page
    submit_btn = page.locator("[role='button'], button").filter(has_text=re.compile(submit_rx, re.I)).last
    if await submit_btn.count() == 0 or not await submit_btn.is_visible():
        submit_btn = await ctrl.smart_locate(
            "mbs_submit_btn",
            [
                "[role='button']:has-text('Schedule')",
                "[role='button']:has-text('Lên lịch')",
                "[role='button']:has-text('Share')",
                "[role='button']:has-text('Chia sẻ')",
                "[role='button']:has-text('Save')",
                "[role='button']:has-text('Lưu')",
            ],
            f"Final primary submit button at bottom right matching {submit_rx}",
            timeout=15000,
        )
    if await submit_btn.get_attribute("aria-disabled") == "true" or await submit_btn.is_disabled():
        raise RuntimeError(f"Nút đăng/lên lịch Meta Business Suite đang bị vô hiệu hóa. Xem ảnh: {shot_path}")

    await safe_click(submit_btn)

    confirmed = False
    for _ in range(30):
        await asyncio.sleep(1.5)
        blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=META_LOGIN_MARKERS)
        if blocked:
            raise SecurityGateError(platform, blocked, str(shot_path))
        if "reels_composer" not in page.url.lower():
            confirmed = True
            break
        body_text = str(await page.evaluate("() => document.body?.innerText || ''") or "")
        if _is_mbs_confirmation_text(body_text):
            confirmed = True
            break

    if not confirmed:
        await shot(page, shot_path)
        raise RuntimeError(f"Meta Business Suite không xác nhận hoàn tất cho {video_name}.")
