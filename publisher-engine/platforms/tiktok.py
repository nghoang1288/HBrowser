"""TikTok Studio upload / draft / schedule adapter via HumanController."""
from __future__ import annotations

import asyncio
from datetime import datetime
import re
import time
from pathlib import Path
from typing import Any, Dict

from core.human_controller import HumanController, SecurityGateError
from .common import PublishResult, STUDIO_URLS, build_shot_path, parse_schedule_dt


async def _dismiss_popups(ctrl: HumanController) -> None:
    page = ctrl.page
    for _ in range(4):
        clicked = False
        for txt in ("Cho phép", "Allow", "Bật", "Turn on", "Đã hiểu", "Got it", "Skip"):
            loc = page.get_by_role("button", name=txt, exact=True)
            cnt = await loc.count()
            for i in range(cnt):
                btn = loc.nth(i)
                if await btn.is_visible():
                    await ctrl.human_click(btn, description=f"dismiss '{txt}'")
                    await ctrl.pause(0.35, 0.6)
                    clicked = True
                    break
            if clicked:
                break
        if not clicked:
            break


async def _dismiss_cover_modal_if_open(ctrl: HumanController) -> None:
    """Close TikTok cover editor dialog if an accidental click opened it."""
    page = ctrl.page
    cover_hdr = page.get_by_text(re.compile(r"^(Chỉnh sửa ảnh bìa|Edit cover)$", re.I)).first
    try:
        if await cover_hdr.count() == 0 or not await cover_hdr.is_visible():
            return
    except Exception:
        return
    ctrl.log("Đóng hộp thoại Chỉnh sửa ảnh bìa đang mở...")
    for txt in ("Hủy", "Cancel", "Đóng", "Close"):
        btns = page.get_by_role("button", name=txt, exact=True)
        cnt = await btns.count()
        for i in range(cnt - 1, -1, -1):
            btn = btns.nth(i)
            try:
                if await btn.is_visible():
                    await btn.evaluate("el => el.click()")
                    await asyncio.sleep(0.4)
                    return
            except Exception:
                continue
    await page.keyboard.press("Escape")
    await asyncio.sleep(0.4)


async def _scroll_schedule_anchor(ctrl: HumanController, anchor: Any) -> None:
    """Center the schedule date/time field inside the viewport before opening any popover."""
    try:
        await anchor.evaluate("el => el.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' })")
        await ctrl.pause(0.25, 0.4)
    except Exception:
        pass


_SCROLL_POPOVER_JS = """el => {
    let p = el.parentElement;
    while (p && p !== document.body) {
        const st = getComputedStyle(p);
        if ((st.overflowY === 'auto' || st.overflowY === 'scroll' || st.overflowY === 'overlay') && p.scrollHeight > p.clientHeight + 2) {
            const er = el.getBoundingClientRect();
            const pr = p.getBoundingClientRect();
            const prevSB = p.style.scrollBehavior;
            p.style.scrollBehavior = 'auto';
            p.scrollTop += (er.top + er.height / 2) - (pr.top + pr.height / 2);
            p.style.scrollBehavior = prevSB;
            return true;
        }
        p = p.parentElement;
    }
    el.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
    return false;
}"""

_DOM_CLICK_WRAPPER_JS = """el => {
    const target = el.closest('[role="option"], [class*="option-item"], li, button') || el.parentElement || el;
    const opts = { bubbles: true, cancelable: true, view: window };
    for (const node of (target === el ? [el] : [target, el])) {
        for (const ev of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
            try {
                node.dispatchEvent(new MouseEvent(ev, opts));
            } catch (_) {}
        }
    }
    try { target.click(); } catch (_) {}
    if (target !== el) { try { el.click(); } catch (_) {} }
}"""


async def _click_popover_item(
    ctrl: HumanController,
    item_locator: Any,
    description: str,
    timeout: int = 8000,
) -> bool:
    """Scroll only inside the popover container, verify unobstructed bounds, then click safely."""
    await item_locator.wait_for(state="attached", timeout=timeout)
    await item_locator.evaluate(_SCROLL_POPOVER_JS)
    await ctrl.pause(0.18, 0.3)

    info = await item_locator.evaluate(
        """el => {
            const er = el.getBoundingClientRect();
            if (!er || er.width <= 0 || er.height <= 0) return { ok: false };
            const cx = er.left + er.width / 2;
            const cy = er.top + er.height / 2;
            const vw = window.innerWidth || 1280;
            const vh = window.innerHeight || 800;
            if (cx < 10 || cx > vw - 10 || cy < 10 || cy > vh - 10) return { ok: false, cx, cy };
            let p = el.parentElement;
            while (p && p !== document.body) {
                const st = getComputedStyle(p);
                if ((st.overflowY === 'auto' || st.overflowY === 'scroll' || st.overflowY === 'overlay') && p.scrollHeight > p.clientHeight + 2) {
                    const pr = p.getBoundingClientRect();
                    if (cx < pr.left + 1 || cx > pr.right - 1 || cy < pr.top + 1 || cy > pr.bottom - 1) {
                        return { ok: false, cx, cy };
                    }
                    break;
                }
                p = p.parentElement;
            }
            const hit = document.elementFromPoint(cx, cy);
            const sameNode = Boolean(hit && (el === hit || el.contains(hit) || hit.contains(el)));
            return { ok: sameNode, cx, cy, w: er.width };
        }"""
    )

    if info and info.get("ok"):
        if description:
            ctrl.log(f"Popover click -> {description}")
        cx = float(info["cx"])
        cy = float(info["cy"])
        target_w = max(16.0, float(info.get("w") or 24.0))
        if ctrl.motion:
            try:
                if ctrl._is_mobile:
                    await ctrl.motion.touch_tap(cx, cy, target_width=max(24.0, target_w))
                else:
                    await ctrl._ensure_pointer()
                    await ctrl.motion.glide_to(cx, cy, target_width=target_w)
                    await ctrl.pause(0.05, 0.14)
                    await ctrl.motion.tap()
                return True
            except Exception as exc:
                ctrl.log(f"Popover Motion fallback ({exc}) -> DOM click")
        else:
            try:
                await ctrl.page.mouse.click(cx, cy)
                return True
            except Exception:
                pass

    ctrl.log(f"Popover DOM fallback -> {description} (info={info})")
    await item_locator.evaluate(_DOM_CLICK_WRAPPER_JS)
    return True


def _matches_picked_date_time(
    dt: datetime,
    picked_date: str,
    picked_time: str,
    is_tux: bool = False,
) -> bool:
    """Validate displayed date/time text against the target schedule across VN/EN/truncated UI formats."""
    d_str = (picked_date or "").strip()
    t_str = (picked_time or "").strip()
    hh = f"{dt.hour:02d}"
    mm = f"{dt.minute:02d}"
    time_ok = (f"{hh}:{mm}" in t_str) or (f"{dt.hour}:{mm}" in t_str)
    if not time_ok:
        return False

    d_low = d_str.lower()
    day_ok = bool(re.search(rf"(?<!\d)0?{dt.day}(?!\d)", d_str))
    if "tháng " in d_low and f"tháng {dt.month}" not in d_low:
        return False

    if is_tux:
        if f"{dt:%Y-%m-%d}" in d_str:
            return True
        month_ok = (
            f"-{dt.month:02d}-" in d_str
            or f"/{dt.month}/" in d_str
            or f"/{dt.month:02d}/" in d_str
            or f"tháng {dt.month}" in d_low
            or dt.strftime("%b").lower() in d_low
        )
        return day_ok and month_ok

    month_or_year_ok = (
        str(dt.year) in d_str
        or f"tháng {dt.month}" in d_low
        or dt.strftime("%b").lower() in d_low
        or f"/{dt.month}" in d_str
        or f"-{dt.month:02d}" in d_str
    )
    return day_ok and month_or_year_ok


async def _find_timepicker_button(page: Any, kind: str, value_2d: str, value_int: int) -> Any:
    """Locate Hour or Minute button in New Combobox TimePicker via aria-label or column fallback."""
    if kind == "hour":
        primary = page.locator(
            f"button.TimePicker__item[aria-label='Hours {value_2d}'], "
            f"button.TimePicker__item[aria-label='Hours {value_int}']"
        ).first
        if await primary.count() > 0:
            return primary
        cols = page.locator("div:has(> button.TimePicker__item), ul:has(> li > button.TimePicker__item)")
        if await cols.count() >= 1:
            col_item = (
                cols.first.locator("button.TimePicker__item")
                .filter(has_text=re.compile(rf"^(?:{re.escape(value_2d)}|{value_int})$"))
                .first
            )
            if await col_item.count() > 0:
                return col_item
        return (
            page.locator("button.TimePicker__item")
            .filter(has_text=re.compile(rf"^(?:{re.escape(value_2d)}|{value_int})$"))
            .first
        )

    primary = page.locator(
        f"button.TimePicker__item[aria-label='Minutes {value_2d}'], "
        f"button.TimePicker__item[aria-label='Minutes {value_int}']"
    ).first
    if await primary.count() > 0:
        return primary
    cols = page.locator("div:has(> button.TimePicker__item), ul:has(> li > button.TimePicker__item)")
    if await cols.count() >= 2:
        col_item = (
            cols.nth(1)
            .locator("button.TimePicker__item")
            .filter(has_text=re.compile(rf"^(?:{re.escape(value_2d)}|{value_int})$"))
            .first
        )
        if await col_item.count() > 0:
            return col_item
    return (
        page.locator("button.TimePicker__item")
        .filter(has_text=re.compile(rf"^{re.escape(value_2d)}$"))
        .last
    )


async def _find_visible_tux_option(page: Any, side_cls: str, val_2d: str) -> Any:
    """Return the first visible TUX timepicker span matching the exact 2-digit value."""
    cand = page.locator(f"span.tiktok-timepicker-option-text.{side_cls}").filter(
        has_text=re.compile(rf"^\s*{re.escape(val_2d)}\s*$")
    )
    cnt = await cand.count()
    for i in range(cnt):
        item = cand.nth(i)
        try:
            if await item.is_visible():
                return item
        except Exception:
            continue
    return cand.first


def _tux_time_matches(val: str, dt: datetime) -> bool:
    """Check whether TUX time input text matches HH:MM."""
    t_str = (val or "").strip()
    hh = f"{dt.hour:02d}"
    mm = f"{dt.minute:02d}"
    return (f"{hh}:{mm}" in t_str) or (f"{dt.hour}:{mm}" in t_str)


async def _ensure_tux_timepicker_open(ctrl: HumanController, time_in: Any, side_cls: str, val_2d: str) -> Any:
    """Ensure the TUX timepicker popover is open and return the matching visible option."""
    page = ctrl.page
    opt = await _find_visible_tux_option(page, side_cls, val_2d)
    try:
        is_vis = await opt.count() > 0 and await opt.is_visible()
    except Exception:
        is_vis = False
    if not is_vis:
        ctrl.log("TUX timepicker đóng -> mở lại để chọn giá trị")
        await _scroll_schedule_anchor(ctrl, time_in)
        await ctrl.human_click(time_in, description="reopen TUX time input")
        await ctrl.pause(0.3, 0.5)
        await page.locator("span.tiktok-timepicker-option-text").first.wait_for(state="attached", timeout=5000)
        opt = await _find_visible_tux_option(page, side_cls, val_2d)
    return opt


async def _apply_schedule(ctrl: HumanController, dt: Any) -> bool:
    page = ctrl.page
    hh = f"{dt.hour:02d}"
    mm = f"{dt.minute:02d}"
    now_dt = datetime.now()
    month_diff = (dt.year - now_dt.year) * 12 + (dt.month - now_dt.month)

    for attempt in range(2):
        await _dismiss_cover_modal_if_open(ctrl)
        await _dismiss_popups(ctrl)

        radio = page.locator("input[type='radio'][value='schedule']").first
        if await radio.count() > 0 and not await radio.is_checked():
            lbl = page.locator("label:has(input[type='radio'][value='schedule'])").first
            await ctrl.human_click(lbl, description="Schedule radio")
            await ctrl.pause(0.5, 0.9)
            await _dismiss_popups(ctrl)

        if await radio.count() > 0 and not await radio.is_checked():
            lbl = page.locator("label:has(input[type='radio'][value='schedule'])").first
            await ctrl.human_click(lbl, description="Schedule radio retry")
            await ctrl.pause(0.5, 0.9)

        date_trigger = page.locator("[role='combobox'][aria-label='Select date']").first
        tux_inputs = page.locator("div[data-e2e='schedule_container'] input.TUXTextInputCore-input")

        for _ in range(20):
            if await date_trigger.count() > 0 and await date_trigger.is_visible():
                break
            if await tux_inputs.count() >= 2 and await tux_inputs.nth(1).is_visible():
                break
            await asyncio.sleep(0.5)

        if await date_trigger.count() > 0 and await date_trigger.is_visible():
            time_trigger = page.locator("[role='combobox'][aria-label='Select time']").first
            await _scroll_schedule_anchor(ctrl, date_trigger)
            await ctrl.human_click(date_trigger, description="date combobox")
            await ctrl.pause(0.3, 0.5)
            for _ in range(max(0, month_diff)):
                nxt = page.locator("button[aria-label='Next month']").last
                if await nxt.count() > 0:
                    await _click_popover_item(ctrl, nxt, "next month")
                    await ctrl.pause(0.3, 0.45)
            day_btn = (
                page.locator("button.DatePicker__day[data-outside='false']:not([disabled])")
                .filter(has_text=re.compile(rf"^{dt.day}$"))
                .first
            )
            await _click_popover_item(ctrl, day_btn, f"day {dt.day}")
            await ctrl.pause(0.35, 0.55)

            await _scroll_schedule_anchor(ctrl, time_trigger)
            await ctrl.human_click(time_trigger, description="time combobox")
            await ctrl.pause(0.35, 0.55)
            await page.locator("button.TimePicker__item").first.wait_for(state="attached", timeout=5000)

            hr_btn = await _find_timepicker_button(page, "hour", hh, dt.hour)
            await _click_popover_item(ctrl, hr_btn, f"hour {hh}")
            await ctrl.pause(0.25, 0.4)

            min_btn = await _find_timepicker_button(page, "minute", mm, dt.minute)
            if await min_btn.count() == 0:
                ctrl.log("TimePicker popover đóng sau khi chọn giờ -> mở lại để chọn phút")
                await ctrl.human_click(time_trigger, description="reopen time combobox")
                await ctrl.pause(0.3, 0.5)
                await page.locator("button.TimePicker__item").first.wait_for(state="attached", timeout=5000)
                min_btn = await _find_timepicker_button(page, "minute", mm, dt.minute)
            await _click_popover_item(ctrl, min_btn, f"minute {mm}")
            await ctrl.pause(0.3, 0.5)
            await page.keyboard.press("Escape")
            await ctrl.pause(0.3, 0.45)
            await _dismiss_cover_modal_if_open(ctrl)

            picked_date = ((await date_trigger.text_content()) or (await date_trigger.inner_text()) or "").strip()
            picked_time = ((await time_trigger.text_content()) or (await time_trigger.inner_text()) or "").strip()
            ctrl.log(f"TikTok Schedule (attempt {attempt + 1}) -> date='{picked_date}', time='{picked_time}'")
            if _matches_picked_date_time(dt, picked_date, picked_time, is_tux=False):
                return True
            await ctrl.pause(0.5, 0.8)
            continue

        if await tux_inputs.count() >= 2:
            time_in = tux_inputs.nth(0)
            date_in = tux_inputs.nth(1)
            await _scroll_schedule_anchor(ctrl, date_in)
            await ctrl.human_click(date_in, description="TUX date input")
            await ctrl.pause(0.35, 0.5)
            cal = page.locator(".calendar-wrapper").last
            await cal.wait_for(state="visible", timeout=5000)
            for _ in range(max(0, month_diff)):
                nxt = cal.locator("span.arrow").last
                if await nxt.count() > 0:
                    await _click_popover_item(ctrl, nxt, "next month")
                    await ctrl.pause(0.3, 0.45)
            day_span = cal.locator("span.day.valid").filter(has_text=re.compile(rf"^{dt.day}$")).first
            if await day_span.count() == 0:
                day_span = cal.locator("span.day").filter(has_text=re.compile(rf"^{dt.day}$")).first
            await _click_popover_item(ctrl, day_span, f"day {dt.day}")
            await ctrl.pause(0.35, 0.55)

            await _scroll_schedule_anchor(ctrl, time_in)
            await ctrl.human_click(time_in, description="TUX time input")
            await ctrl.pause(0.35, 0.55)
            await page.locator("span.tiktok-timepicker-option-text").first.wait_for(state="attached", timeout=5000)

            hr_el = await _find_visible_tux_option(page, "tiktok-timepicker-left", hh)
            await _click_popover_item(ctrl, hr_el, f"hour {hh}")
            await ctrl.pause(0.35, 0.55)

            cur_after_hr = ((await time_in.input_value()) or "").strip()
            if not (cur_after_hr.startswith(f"{hh}:") or cur_after_hr.startswith(f"{dt.hour}:")):
                hr_el = await _ensure_tux_timepicker_open(ctrl, time_in, "tiktok-timepicker-left", hh)
                try:
                    await hr_el.locator("xpath=..").click(timeout=3000)
                except Exception:
                    await _click_popover_item(ctrl, hr_el, f"hour {hh} retry")
                await ctrl.pause(0.3, 0.45)

            mn_el = await _ensure_tux_timepicker_open(ctrl, time_in, "tiktok-timepicker-right", mm)
            await _click_popover_item(ctrl, mn_el, f"minute {mm}")
            await ctrl.pause(0.3, 0.45)

            cur_time = ((await time_in.input_value()) or "").strip()
            if not _tux_time_matches(cur_time, dt):
                ctrl.log(f"TUX minute {mm} chưa khớp (nhận '{cur_time}') -> thử wrapper click")
                mn_el = await _ensure_tux_timepicker_open(ctrl, time_in, "tiktok-timepicker-right", mm)
                try:
                    await mn_el.evaluate(_SCROLL_POPOVER_JS)
                    mn_wrap = mn_el.locator("xpath=..")
                    try:
                        await mn_wrap.click(timeout=3000)
                    except Exception:
                        await mn_el.click(timeout=3000)
                except Exception as exc:
                    ctrl.log(f"TUX minute wrapper click error: {exc}")
                await ctrl.pause(0.25, 0.4)
                cur_time = ((await time_in.input_value()) or "").strip()

            if not _tux_time_matches(cur_time, dt):
                ctrl.log(f"TUX minute {mm} vẫn là '{cur_time}' -> thử DOM wrapper events")
                mn_el = await _ensure_tux_timepicker_open(ctrl, time_in, "tiktok-timepicker-right", mm)
                await mn_el.evaluate(_DOM_CLICK_WRAPPER_JS)
                await ctrl.pause(0.25, 0.4)
                cur_time = ((await time_in.input_value()) or "").strip()

            if not _tux_time_matches(cur_time, dt):
                try:
                    is_ro = bool(await time_in.evaluate("el => Boolean(el.readOnly)"))
                except Exception:
                    is_ro = True
                if not is_ro:
                    ctrl.log(f"TUX minute {mm} nhập trực tiếp '{hh}:{mm}'")
                    await ctrl.human_type(time_in, f"{hh}:{mm}", clear_first=True, description="TUX time direct fallback")
                    await page.keyboard.press("Enter")
                    await ctrl.pause(0.25, 0.4)

            title_hdr = page.locator("div[data-e2e='schedule_container'] .scheduled-title-container").first
            try:
                if await title_hdr.count() > 0 and await title_hdr.is_visible():
                    await title_hdr.click(timeout=2000)
                else:
                    await page.keyboard.press("Escape")
            except Exception:
                await page.keyboard.press("Escape")
            await ctrl.pause(0.3, 0.5)
            await _dismiss_cover_modal_if_open(ctrl)

            picked_date = (await date_in.input_value()).strip()
            picked_time = (await time_in.input_value()).strip()
            ctrl.log(f"TikTok Schedule (TUX attempt {attempt + 1}) -> date='{picked_date}', time='{picked_time}'")
            if _matches_picked_date_time(dt, picked_date, picked_time, is_tux=True):
                return True
            await ctrl.pause(0.5, 0.8)
            continue

        raise RuntimeError("Không tìm thấy bộ chọn ngày/giờ trên TikTok Studio.")

    return False


async def _add_sound(
    ctrl: HumanController,
    query: str,
    volume_db: float = -18.0,
    match_text: str | None = None,
) -> None:
    """Open TikTok Studio Sound editor, search an audio track, set dB volume, and Save."""
    page = ctrl.page
    sound_btn = page.locator(
        "button.editor-entrance:has-text('Âm thanh'), button.editor-entrance:has-text('Sounds')"
    ).last
    await sound_btn.wait_for(state="visible", timeout=15000)
    await ctrl.human_click(sound_btn, description="TikTok Sounds button")
    await asyncio.sleep(2.5)
    await _dismiss_popups(ctrl)

    search_in = page.locator(
        "input.TextInput__input[placeholder*='Tìm kiếm âm thanh' i], input.TextInput__input[placeholder*='Search' i]"
    ).first
    await ctrl.human_type(search_in, query, clear_first=True, description="TikTok Sound search")
    await page.keyboard.press("Enter")
    await asyncio.sleep(2.8)
    await search_in.evaluate("el => el.blur()")
    await ctrl.pause(0.25, 0.4)

    picked = await page.evaluate(
        """(matchText) => {
            const btns = Array.from(document.querySelectorAll('button')).filter(b => {
                const r = b.getBoundingClientRect();
                return r.x > 250 && r.x < 450 && r.y > 210 && r.y < 700 && r.width > 20 && r.width < 60;
            });
            if (!btns.length) return null;
            let chosen = btns[0];
            let rowText = '';
            for (const b of btns) {
                const row = b.parentElement?.parentElement || b.parentElement;
                const txt = (row?.innerText || '').replace(/\\s+/g, ' ').trim();
                if (!rowText) rowText = txt;
                if (matchText && txt.toLowerCase().includes(matchText.toLowerCase())) {
                    chosen = b;
                    rowText = txt;
                    break;
                }
            }
            const rect = chosen.getBoundingClientRect();
            return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2, w: rect.width, rowText };
        }""",
        match_text,
    )
    if not picked:
        raise RuntimeError(f"Không tìm thấy kết quả âm thanh TikTok cho từ khóa '{query}'.")

    if ctrl.motion and not ctrl._is_mobile:
        try:
            await ctrl._ensure_pointer()
            await ctrl.motion.glide_to(picked["x"], picked["y"], target_width=max(24.0, float(picked["w"])))
            await ctrl.pause(0.05, 0.14)
            await ctrl.motion.tap()
        except Exception:
            await page.mouse.click(picked["x"], picked["y"])
    else:
        await page.mouse.click(picked["x"], picked["y"])

    ctrl.log(f"Đã gắn nhạc TikTok: '{picked['rowText']}'")
    await asyncio.sleep(1.5)

    slider = page.locator("div.PropSettingSliderInput__sliderInput[role='slider']").first
    await slider.wait_for(state="visible", timeout=10000)
    s_min = float(await slider.get_attribute("aria-valuemin") or -60)
    s_max = float(await slider.get_attribute("aria-valuemax") or 20)
    target_db = max(s_min, min(s_max, float(volume_db)))
    await slider.evaluate("el => el.scrollIntoView({block: 'center', inline: 'center'})")
    await ctrl.pause(0.18, 0.3)
    box = await slider.bounding_box()
    if box:
        ratio = (target_db - s_min) / max(1.0, (s_max - s_min))
        sx = box["x"] + box["width"] * ratio
        sy = box["y"] + box["height"] / 2
        await page.mouse.click(sx, sy)
        await ctrl.pause(0.25, 0.4)
        for _ in range(15):
            cur = float(await slider.get_attribute("aria-valuenow") or 0)
            if abs(cur - target_db) < 0.5:
                break
            await page.keyboard.press("ArrowRight" if cur < target_db else "ArrowLeft")
            await asyncio.sleep(0.08)
    final_db = await slider.get_attribute("aria-valuenow")
    ctrl.log(f"Âm lượng nhạc nền -> {final_db} dB (mục tiêu {volume_db} dB)")

    save_btn = None
    for txt in ("Lưu", "Save"):
        loc = page.get_by_role("button", name=txt, exact=True)
        cnt = await loc.count()
        for i in range(cnt):
            b = loc.nth(i)
            if await b.is_visible():
                save_btn = b
                break
        if save_btn is not None:
            break
    if save_btn is None:
        raise RuntimeError("Không tìm thấy nút Lưu / Save trong trình chỉnh sửa âm thanh TikTok.")

    await save_btn.evaluate("el => el.scrollIntoView({block: 'center', inline: 'center'})")
    await ctrl.pause(0.2, 0.35)
    vw, vh = await page.evaluate("() => [window.innerWidth, window.innerHeight]")
    sbox = await save_btn.bounding_box()
    if sbox and 0 <= sbox["x"] + sbox["width"] / 2 < vw and 0 <= sbox["y"] + sbox["height"] / 2 < vh:
        await ctrl.human_click(save_btn, description="Save sound")
    else:
        await save_btn.evaluate("el => el.click()")

    panel = page.locator(".MusicPanelContainer__root")
    try:
        await panel.wait_for(state="hidden", timeout=8000)
    except Exception:
        await save_btn.evaluate("el => el.click()")
        await panel.wait_for(state="hidden", timeout=25000)
    ctrl.log("Đã lưu âm thanh và quay lại màn hình đăng TikTok.")

    await asyncio.sleep(1.5)
    await page.locator("button[data-e2e='post_video_button']").first.wait_for(state="visible", timeout=30000)


async def inspect_tiktok(context: Any, screenshot_dir: Path) -> Dict[str, Any]:
    """Inspect TikTok Studio upload page login/captcha state and DOM controls."""
    ctrl = HumanController("tiktok")
    shot_path = build_shot_path(screenshot_dir, "inspect", "tiktok")
    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        await page.goto(STUDIO_URLS["tiktok"], wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(3.0)
        blocked = await ctrl.check_security_gate(shot_path)
        shot_out = str(shot_path) if blocked and shot_path.exists() else ""
        if not blocked:
            shot_out = await ctrl.safe_screenshot(shot_path, full_page=False, timeout=10000)
        dom_info = await page.evaluate(
            """() => {
                const buttons = Array.from(document.querySelectorAll('button')).map(b => (b.innerText || '').trim()).filter(Boolean);
                const inputs = Array.from(document.querySelectorAll('input')).map(i => ({type: i.type, value: i.value, name: i.name, placeholder: i.placeholder}));
                const editables = document.querySelectorAll('div[contenteditable="true"]').length;
                const labels = Array.from(document.querySelectorAll('label')).map(l => (l.innerText || '').trim()).filter(Boolean);
                return {url: location.href, title: document.title, editables, buttons: buttons.slice(0, 25), inputs: inputs.slice(0, 20), labels: labels.slice(0, 20)};
            }"""
        )
        return {
            "platform": "tiktok",
            "blocked": bool(blocked),
            "message": blocked or "TikTok Studio đã sẵn sàng.",
            "url": dom_info.get("url") or page.url,
            "title": dom_info.get("title") or "",
            "channel_id": "",
            "shorts_count": None,
            "screenshot": shot_out,
            "dom": dom_info,
        }
    finally:
        await ctrl.close()


async def publish_tiktok(
    context: Any,
    manifest: Dict[str, Any],
    mode: str,
    schedule_str: str | None,
    screenshot_dir: Path,
) -> PublishResult:
    ctrl = HumanController("tiktok")
    folder_name = manifest.get("folder_name") or f"project_{manifest.get('project_id', 'x')}"
    shot_path = build_shot_path(screenshot_dir, folder_name, "tiktok")
    video_path = Path(manifest["video_path"])
    if not video_path.is_file():
        raise FileNotFoundError(f"Không thấy video: {video_path}")

    schedule_dt = parse_schedule_dt(schedule_str, min_minutes_ahead=15, max_days_ahead=10, minute_step=5)

    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        ctrl.log("Đang mở TikTok Studio...")
        await page.goto(STUDIO_URLS["tiktok"], wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(3.0)

        blocked = await ctrl.check_security_gate(shot_path)
        if blocked:
            raise SecurityGateError("tiktok", blocked, str(shot_path))

        await _dismiss_popups(ctrl)
        file_in = page.locator("input[type='file']")
        trigger = page.locator(
            "button:has-text('Select video'), button:has-text('Chọn video'), div:has-text('Select video to upload')"
        )
        for _ in range(12):
            if await file_in.count() > 0 or (await trigger.count() > 0 and await trigger.first.is_visible()):
                break
            await asyncio.sleep(0.5)
        await ctrl.human_upload_file(file_in, video_path, fallback_button_locator=trigger)

        ctrl.log("Đang chờ TikTok Studio xử lý video...")
        deadline = time.time() + 240
        ready = False
        while time.time() < deadline:
            blocked = await ctrl.check_security_gate(shot_path)
            if blocked:
                raise SecurityGateError("tiktok", blocked, str(shot_path))
            ready = await page.evaluate(
                """() => {
                    const hasVideo = !!document.querySelector('video');
                    const postBtn = document.querySelector('button[data-e2e="post_video_button"]')
                        || Array.from(document.querySelectorAll('button')).find(b => {
                            const t = (b.innerText || '').trim().toLowerCase();
                            return ['post', 'schedule', 'publish', 'đăng', 'lên lịch'].includes(t);
                        });
                    const body = (document.body?.innerText || '').toLowerCase();
                    const uploadedSignal = hasVideo || body.includes('replace') || body.includes('thay thế') || body.includes('uploaded');
                    return Boolean(uploadedSignal && postBtn && !postBtn.disabled);
                }"""
            )
            if ready:
                await _dismiss_popups(ctrl)
                break
            await asyncio.sleep(2.0)

        if not ready:
            await ctrl.safe_screenshot(shot_path, full_page=False, timeout=10000)
            raise RuntimeError("Quá thời gian chờ TikTok Studio tải lên video.")

        tiktok_sound = (manifest.get("tiktok_sound") or "").strip()
        if tiktok_sound:
            await _add_sound(
                ctrl,
                tiktok_sound,
                volume_db=float(manifest.get("tiktok_sound_db", -18.0)),
                match_text=(manifest.get("tiktok_sound_match") or "").strip() or None,
            )

        caption = manifest.get("full_caption") or manifest.get("title") or ""
        editor = await ctrl.smart_locate(
            "tiktok_caption_editor",
            [
                "div[contenteditable='true']",
                "[role='textbox'][contenteditable='true']",
                ".public-DraftEditor-content",
            ],
            "TikTok Studio caption editor input box",
            timeout=15000,
        )
        await ctrl.human_type(editor, caption, clear_first=True, description="TikTok caption")

        if schedule_dt:
            ok_sched = await _apply_schedule(ctrl, schedule_dt)
            if not ok_sched:
                await ctrl.safe_screenshot(shot_path, full_page=False, timeout=10000)
                raise RuntimeError("Không thể xác nhận ngày/giờ hẹn đăng trên TikTok Studio.")

        shot_out = await ctrl.safe_screenshot(shot_path, full_page=False, timeout=10000)

        if mode == "preview":
            ctrl.keep_page_open = True
            ctrl.log("Dry-run Preview hoàn tất (đã dừng trước nút Đăng).")
            return PublishResult(
                platform="tiktok",
                status="preview_ready",
                mode=mode,
                message="Đã nạp video & điền caption (dừng kiểm tra trước khi đăng).",
                screenshot=shot_out,
                scheduled_at=schedule_dt.strftime("%Y-%m-%d %H:%M") if schedule_dt else "",
            )

        if mode == "draft":
            draft_btn = await ctrl.smart_locate(
                "tiktok_draft_button",
                [
                    "button:has-text('Save draft')",
                    "button:has-text('Lưu bản nháp')",
                    "button[data-e2e*='draft' i]",
                ],
                "Save draft button on TikTok Studio",
                timeout=10000,
            )
            await ctrl.human_click(draft_btn, description="Save draft")
            await asyncio.sleep(3.5)
            shot_out = await ctrl.safe_screenshot(shot_path, full_page=False, timeout=10000)
            return PublishResult(
                platform="tiktok",
                status="draft_saved",
                mode=mode,
                message="Đã lưu bản nháp trên TikTok Studio.",
                screenshot=shot_out,
            )

        # mode == "publish"
        post_btn = await ctrl.smart_locate(
            "tiktok_post_button",
            [
                "button[data-e2e='post_video_button']",
                "button:has-text('Schedule')",
                "button:has-text('Post')",
                "button:has-text('Lên lịch')",
                "button:has-text('Đăng')",
            ],
            "Final Schedule or Post submit button on TikTok Studio",
            timeout=15000,
        )
        for _ in range(30):
            if not await post_btn.is_disabled():
                break
            await asyncio.sleep(1.0)
        if await post_btn.is_disabled():
            raise RuntimeError("Nút Đăng / Lên lịch vẫn đang bị vô hiệu hóa.")

        await ctrl.human_click(post_btn, description="Schedule / Post button")
        await asyncio.sleep(3.5)

        for txt in ("Schedule", "Lên lịch", "Schedule now", "Lên lịch ngay", "Post now", "Đăng ngay", "Continue", "Tiếp tục"):
            cbtn = page.locator("[role='dialog']").get_by_role("button", name=txt, exact=True).last
            if await cbtn.count() > 0 and await cbtn.is_visible():
                await ctrl.human_click(cbtn, description=f"confirm '{txt}'")
                await asyncio.sleep(3.5)
                break

        for _ in range(10):
            if "/content" in page.url or "/manage" in page.url:
                await asyncio.sleep(3.5)
                break
            await asyncio.sleep(1.5)

        blocked = await ctrl.check_security_gate(shot_path)
        if blocked:
            raise SecurityGateError("tiktok", blocked, str(shot_path))

        conf_shot = build_shot_path(screenshot_dir, folder_name, "tiktok", "_confirmed")
        conf_out = await ctrl.safe_screenshot(conf_shot, full_page=False, timeout=10000)
        status = "scheduled" if schedule_dt else "published"
        return PublishResult(
            platform="tiktok",
            status=status,
            mode=mode,
            message=f"Đã {'lên lịch' if schedule_dt else 'đăng'} video lên TikTok Studio thành công.",
            screenshot=conf_out,
            scheduled_at=schedule_dt.strftime("%Y-%m-%d %H:%M") if schedule_dt else "",
        )
    finally:
        await ctrl.close()
