"""Threads video upload, calendar schedule & inspect adapter."""
from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
import re
from typing import Any, Dict, Optional, Tuple

from core.human_controller import HumanController, SecurityGateError
from .common import PublishResult, build_shot_path, clamp_caption, parse_schedule_dt
from .mbs_common import safe_click, shot

THREADS_ORIGIN = "https://www.threads.com"
THREADS_LOGIN_MARKERS = ("/login", "/accounts/login", "/challenge", "/checkpoint", "/two_step")

EN_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}


def _parse_month_heading(text: str) -> Tuple[Optional[int], Optional[int]]:
    """Parse calendar heading like 'Tháng 11 năm 2026' or 'November 2026' -> (year, month)."""
    vi = re.search(r"Tháng\s+(\d{1,2})\s+năm\s+(\d{4})", text or "", re.I)
    if vi:
        return int(vi.group(2)), int(vi.group(1))
    en = re.search(r"([A-Za-z]+)\s+(\d{4})", text or "")
    if en and en.group(1).lower() in EN_MONTHS:
        return int(en.group(2)), EN_MONTHS[en.group(1).lower()]
    return None, None


async def _get_calendar_heading(page: Any) -> str:
    """Read visible month/year heading text from Threads schedule popover."""
    return str(
        await page.evaluate(
            """() => {
                const hh = document.querySelector("input[placeholder='hh']");
                const root = hh ? (hh.closest("[role='dialog'], div[style], div") || document.body) : document.body;
                let container = root;
                while (container && container.parentElement && !/Tháng\\s+\\d+\\s+năm\\s+\\d{4}|[A-Za-z]+\\s+20\\d\\d/i.test(container.innerText || '')) {
                    container = container.parentElement;
                }
                const txt = (container ? container.innerText : document.body.innerText) || '';
                const m1 = txt.match(/Tháng\\s+\\d{1,2}\\s+năm\\s+\\d{4}/i);
                if (m1) return m1[0];
                const m2 = txt.match(/(January|February|March|April|May|June|July|August|September|October|November|December)\\s+20\\d{2}/i);
                return m2 ? m2[0] : '';
            }"""
        )
    )


async def _open_composer(ctrl: HumanController, shot_path: Optional[Path] = None) -> Any:
    """Open Threads composer dialog from profile or home page."""
    page = ctrl.page
    new_btn = (
        page.locator("[role='button'], button")
        .filter(has_text=re.compile(r"^(Thread mới|New thread)$", re.I))
        .first
    )
    if await new_btn.count() == 0 or not await new_btn.is_visible():
        new_btn = page.locator("[aria-label='Tạo'], [aria-label='Create']").first
    if await new_btn.count() == 0 or not await new_btn.is_visible():
        if shot_path:
            await shot(page, shot_path)
        raise RuntimeError("Không tìm thấy nút 'Thread mới / New thread'. Hãy kiểm tra đăng nhập Threads.")
    await safe_click(new_btn)
    dialog = page.locator("[role='dialog']").last
    await dialog.wait_for(state="visible", timeout=15000)
    await asyncio.sleep(0.8)
    return dialog


async def _set_threads_schedule(ctrl: HumanController, dt: datetime, shot_path: Path) -> None:
    """Open Threads schedule popover, pick target month/day & HH:MM, click Xong, and verify."""
    page = ctrl.page
    more_btn = page.locator(
        "[role='dialog'] [role='button'][aria-label='Xem thêm'], "
        "[role='dialog'] [role='button'][aria-label='More']"
    ).last
    await more_btn.wait_for(state="visible", timeout=10000)
    await safe_click(more_btn)
    await asyncio.sleep(0.7)

    sched_item = (
        page.locator("[role='menuitem'], [role='button']")
        .filter(has_text=re.compile(r"Lên lịch|Schedule", re.I))
        .last
    )
    await sched_item.wait_for(state="visible", timeout=10000)
    await safe_click(sched_item)

    hh_input = page.locator("input[placeholder='hh']").last
    await hh_input.wait_for(state="visible", timeout=10000)
    await asyncio.sleep(0.5)

    navigated = False
    for _ in range(14):
        heading = await _get_calendar_heading(page)
        cur_y, cur_m = _parse_month_heading(heading)
        if not cur_y or not cur_m:
            await shot(page, shot_path)
            raise RuntimeError(f"Không đọc được tiêu đề tháng trên lịch Threads: '{heading}'")
        diff = (dt.year - cur_y) * 12 + (dt.month - cur_m)
        if diff == 0:
            navigated = True
            break
        nav_sel = (
            "button[aria-label='Tháng sau'], button[aria-label='Next month'], [role='button'][aria-label='Tháng sau']"
            if diff > 0
            else "button[aria-label='Tháng trước'], button[aria-label='Previous month'], [role='button'][aria-label='Tháng trước']"
        )
        nav_btn = page.locator(nav_sel).last
        if await nav_btn.count() == 0:
            await shot(page, shot_path)
            raise RuntimeError(f"Không thấy nút chuyển tháng lịch Threads ({nav_sel}).")
        await safe_click(nav_btn)
        await asyncio.sleep(0.45)

    if not navigated:
        await shot(page, shot_path)
        raise RuntimeError(f"Không thể chuyển lịch Threads tới {dt:%Y-%m}.")

    day_result = await page.evaluate(
        """(targetDay) => {
            const hh = document.querySelector("input[placeholder='hh']");
            if (!hh) return {ok: false, reason: 'missing hh input'};
            let root = hh.parentElement;
            while (root && root.parentElement && !/Tháng\\s+\\d+\\s+năm\\s+\\d{4}|20\\d{2}/i.test(root.innerText || '')) {
                root = root.parentElement;
            }
            if (!root) root = document.body;
            let raw = Array.from(root.querySelectorAll('*')).filter(el =>
                el.children.length === 0 && /^\\d{1,2}$/.test((el.innerText || '').trim()) && el.closest("[role='gridcell']")
            );
            if (raw.length === 0) {
                raw = Array.from(root.querySelectorAll('*')).filter(el =>
                    el.children.length === 0 && /^\\d{1,2}$/.test((el.innerText || '').trim())
                );
            }
            const firstOne = raw.findIndex(el => (el.innerText || '').trim() === '1');
            if (firstOne < 0) return {ok: false, reason: 'day 1 not found in grid', count: raw.length};
            let endIdx = raw.length;
            for (let i = firstOne + 20; i < raw.length; i++) {
                if ((raw[i].innerText || '').trim() === '1') {
                    endIdx = i;
                    break;
                }
            }
            const monthCells = raw.slice(firstOne, endIdx);
            const match = monthCells.find(el => (el.innerText || '').trim() === String(targetDay));
            if (!match) {
                return {ok: false, reason: 'target day not found in current-month slice', sliceTexts: monthCells.map(x => x.innerText.trim())};
            }
            const cell = match.closest("[role='gridcell']") || match;
            if (cell.disabled || cell.getAttribute('aria-disabled') === 'true') {
                return {ok: false, reason: 'target day is disabled', day: targetDay};
            }
            match.click();
            return {ok: true, clicked: match.innerText.trim(), monthCellCount: monthCells.length};
        }""",
        dt.day,
    )
    if not day_result.get("ok"):
        await shot(page, shot_path)
        raise RuntimeError(f"Chọn ngày trên lịch Threads thất bại cho {dt:%Y-%m-%d}: {day_result}")
    await asyncio.sleep(0.4)

    mm_input = page.locator("input[placeholder='mm']").last
    for inp, val in ((hh_input, f"{dt.hour:02d}"), (mm_input, f"{dt.minute:02d}")):
        await inp.click()
        await page.keyboard.press("Control+a")
        await page.keyboard.type(val, delay=35)
        await asyncio.sleep(0.2)

    hh_val = (await hh_input.input_value()).strip()
    mm_val = (await mm_input.input_value()).strip()
    if not (hh_val.isdigit() and int(hh_val) == dt.hour and mm_val.isdigit() and int(mm_val) == dt.minute):
        await shot(page, shot_path)
        raise RuntimeError(f"Giờ hẹn Threads không khớp: nhận {hh_val}:{mm_val}, mong đợi {dt:%H:%M}")

    done_btn = (
        page.locator("[role='button'], button")
        .filter(has_text=re.compile(r"^(Xong|Done)$", re.I))
        .last
    )
    await done_btn.wait_for(state="visible", timeout=8000)
    await safe_click(done_btn)
    await asyncio.sleep(1.0)

    dialog_txt = await page.locator("[role='dialog']").last.inner_text()
    ctrl.log(f"Threads schedule confirmed in composer -> target {dt:%Y-%m-%d %H:%M}")
    has_sched_banner = any(
        k in dialog_txt.lower() for k in ("đăng vào", "scheduled for", "đã lên lịch", "lên lịch vào")
    )
    day_ok = bool(re.search(rf"\b0?{dt.day}\b", dialog_txt)) or bool(
        re.search(
            r"hôm nay|ngày mai|today|tomorrow|thứ\s|chủ nhật|monday|tuesday|wednesday|thursday|friday|saturday|sunday",
            dialog_txt,
            re.I,
        )
    )
    time_ok = (f"{dt.hour:02d}:{dt.minute:02d}" in dialog_txt) or (f"{dt.hour}:{dt.minute:02d}" in dialog_txt)
    if not (has_sched_banner and day_ok and time_ok):
        await shot(page, shot_path)
        raise RuntimeError(
            f"Xác minh badge hẹn lịch Threads thất bại cho {dt:%Y-%m-%d %H:%M}. Mẫu text: {dialog_txt[:300]}"
        )


async def publish_threads(
    context: Any,
    manifest: Dict[str, Any],
    mode: str,
    schedule_str: str | None,
    screenshot_dir: Path,
) -> PublishResult:
    """Upload, preview, or schedule a video post on Threads."""
    ctrl = HumanController("threads")
    folder_name = manifest.get("folder_name") or f"project_{manifest.get('project_id', 'x')}"
    shot_path = build_shot_path(screenshot_dir, folder_name, "threads")
    video_path = Path(manifest["video_path"]).resolve()
    if not video_path.is_file():
        raise FileNotFoundError(f"Không thấy video: {video_path}")

    schedule_dt = parse_schedule_dt(schedule_str, min_minutes_ahead=15, max_days_ahead=75) if mode != "draft" else None
    handle = (manifest.get("threads_handle") or "").strip().lstrip("@")
    target_url = f"{THREADS_ORIGIN}/@{handle}" if handle else THREADS_ORIGIN

    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        ctrl.log(f"Đang mở Threads ({target_url})...")
        await page.evaluate("() => { window.onbeforeunload = null; }")
        await page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(4.0)

        blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=THREADS_LOGIN_MARKERS)
        if blocked:
            raise SecurityGateError("threads", blocked, str(shot_path))

        dialog = await _open_composer(ctrl, shot_path)
        file_input = dialog.locator("input[type='file']").first
        await file_input.wait_for(state="attached", timeout=15000)
        await ctrl.human_upload_file(file_input, video_path)
        ctrl.log(f"Đang tải lên Threads: {video_path.name}...")

        attach_ready = False
        for _ in range(90):
            await asyncio.sleep(1.0)
            blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=THREADS_LOGIN_MARKERS)
            if blocked:
                raise SecurityGateError("threads", blocked, str(shot_path))
            state = await dialog.evaluate(
                """el => {
                    const hasVideo = !!el.querySelector('video');
                    const hasAttachMenu = !!el.querySelector("[aria-label*='Hành động với file đính kèm'], [aria-label*='Attachment'], [aria-label*='Xóa']");
                    const txt = (el.innerText || '').toLowerCase();
                    const failed = txt.includes('không thể tải') || txt.includes('failed to upload') || txt.includes('lỗi tải lên');
                    return {hasVideo, hasAttachMenu, failed};
                }"""
            )
            if state.get("failed"):
                await shot(page, shot_path)
                raise RuntimeError(f"Threads báo lỗi tải video lên cho {video_path.name}.")
            if state.get("hasVideo") and state.get("hasAttachMenu"):
                attach_ready = True
                break
        if not attach_ready:
            await shot(page, shot_path)
            raise RuntimeError(f"Video chưa hoàn tất đính kèm trên Threads cho {video_path.name}.")
        await asyncio.sleep(2.0)

        caption = clamp_caption(manifest.get("full_caption") or manifest.get("title") or "", 500)
        textbox = dialog.locator("div[role='textbox']").first
        await textbox.wait_for(state="visible", timeout=10000)
        await textbox.click()
        await page.keyboard.press("Control+a")
        await page.keyboard.press("Backspace")
        await page.keyboard.insert_text(caption)
        await asyncio.sleep(0.9)

        if schedule_dt:
            await _set_threads_schedule(ctrl, schedule_dt, shot_path)

        submit_rx = r"^\s*(Lên lịch|Schedule)\s*$" if schedule_dt else r"^\s*(Đăng|Post)\s*$"
        submit_btn = (
            dialog.locator("[role='button'], button")
            .filter(has_text=re.compile(submit_rx, re.I))
            .last
        )
        await submit_btn.wait_for(state="visible", timeout=15000)

        for _ in range(45):
            if (await submit_btn.get_attribute("aria-disabled")) != "true" and not await submit_btn.is_disabled():
                break
            await asyncio.sleep(1.0)

        await shot(page, shot_path)

        if mode in ("preview", "draft"):
            ctrl.log("Threads Dry-run Preview hoàn tất (dừng trước nút Đăng / Lên lịch).")
            return PublishResult(
                platform="threads",
                status="preview_ready",
                mode=mode,
                message="Đã nạp video, nội dung & lịch Threads (dừng kiểm tra trước khi đăng).",
                screenshot=str(shot_path),
                scheduled_at=schedule_dt.strftime("%Y-%m-%d %H:%M") if schedule_dt else "",
            )

        if (await submit_btn.get_attribute("aria-disabled")) == "true" or await submit_btn.is_disabled():
            raise RuntimeError(f"Nút Đăng/Lên lịch trên Threads vẫn bị khóa. Xem ảnh: {shot_path}")

        await safe_click(submit_btn)

        confirmed = False
        limit_err: Optional[str] = None
        for _ in range(45):
            await asyncio.sleep(1.0)
            blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=THREADS_LOGIN_MARKERS)
            if blocked:
                raise SecurityGateError("threads", blocked, str(shot_path))
            body_info = await page.evaluate(
                """() => {
                    const dlg = document.querySelector("[role='dialog']");
                    const dlgOpen = !!(dlg && dlg.offsetParent !== null && (dlg.innerText || '').trim().length > 20);
                    const txt = (document.body?.innerText || '').toLowerCase();
                    const toast = txt.includes('đã lên lịch') || txt.includes('scheduled') || txt.includes('đã đăng') || txt.includes('posted');
                    let err = null;
                    for (const m of ['đã đạt giới hạn', 'limit reached', 'maximum number', 'too many', 'không thể lên lịch', 'something went wrong', 'đã xảy ra lỗi']) {
                        if (txt.includes(m)) { err = m; break; }
                    }
                    return {dlgOpen, toast, err};
                }"""
            )
            if body_info.get("err"):
                limit_err = str(body_info["err"])
                break
            if body_info.get("toast") or not body_info.get("dlgOpen"):
                confirmed = True
                break

        if limit_err or not confirmed:
            await shot(page, shot_path)
            raise RuntimeError(f"Threads chưa xác nhận hoàn tất cho {video_path.name} (err={limit_err}).")

        await asyncio.sleep(1.5)
        conf_shot = build_shot_path(screenshot_dir, folder_name, "threads", "_confirmed")
        await shot(page, conf_shot)
        status = "scheduled" if schedule_dt else "published"
        msg = "Đã lên lịch bài video Threads thành công." if schedule_dt else "Đã đăng video lên Threads thành công."
        return PublishResult(
            platform="threads",
            status=status,
            mode=mode,
            message=msg,
            screenshot=str(conf_shot),
            scheduled_at=schedule_dt.strftime("%Y-%m-%d %H:%M") if schedule_dt else "",
        )
    finally:
        try:
            await page.evaluate("() => { window.onbeforeunload = null; }")
        except Exception:
            pass
        await ctrl.close()


async def inspect_threads(
    context: Any,
    screenshot_dir: Path,
    handle: Optional[str] = None,
) -> Dict[str, Any]:
    """Inspect Threads scheduled queue via New thread -> Drafts -> Scheduled tab."""
    ctrl = HumanController("threads")
    shot_path = build_shot_path(screenshot_dir, "inspect", "threads")
    clean_handle = (handle or "").strip().lstrip("@")
    target_url = f"{THREADS_ORIGIN}/@{clean_handle}" if clean_handle else THREADS_ORIGIN

    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        await page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(4.5)
        blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=THREADS_LOGIN_MARKERS)
        sched_count = 0
        view_mode = "profile"
        if not blocked:
            dialog = await _open_composer(ctrl, shot_path)
            drafts_btn = dialog.locator(
                "[aria-label='Bản nháp'], [aria-label='Drafts'], "
                "[role='button'][aria-label*='nháp'], [role='button'][aria-label*='Draft']"
            ).last
            if await drafts_btn.count() > 0 and await drafts_btn.is_visible():
                await safe_click(drafts_btn)
                await asyncio.sleep(1.5)
                sched_tab = (
                    page.locator("[role='tab'], [role='button'], button")
                    .filter(has_text=re.compile(r"Đã lên lịch|Lên lịch|Scheduled", re.I))
                    .first
                )
                if await sched_tab.count() > 0 and await sched_tab.is_visible():
                    await safe_click(sched_tab)
                    await asyncio.sleep(2.0)
                    view_mode = "scheduled_tab"
                else:
                    view_mode = "drafts_modal"
            await shot(page, shot_path)
            sched_count = int(
                await page.evaluate(
                    """() => {
                        const dlgs = document.querySelectorAll("[role='dialog']");
                        const top = dlgs[dlgs.length - 1];
                        if (!top) return 0;
                        const txt = top.innerText || '';
                        const matches = txt.match(/tháng\\s+\\d+|\\d{1,2}:\\d{2}/gi) || [];
                        return matches.length;
                    }"""
                )
            )

        msg = (
            blocked
            if blocked
            else f"Threads @{clean_handle or 'account'} sẵn sàng (mục hẹn hiển thị: {sched_count}, chế độ: {view_mode})."
        )
        return {
            "platform": "threads",
            "blocked": bool(blocked),
            "message": msg,
            "channel_id": f"@{clean_handle}" if clean_handle else "",
            "handle": clean_handle,
            "view_mode": view_mode,
            "shorts_count": sched_count,
            "url": page.url,
            "title": await page.title(),
            "screenshot": str(shot_path),
        }
    finally:
        try:
            await page.evaluate("() => { window.onbeforeunload = null; }")
        except Exception:
            pass
        await ctrl.close()
