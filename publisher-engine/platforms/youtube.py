"""YouTube Studio Shorts upload / schedule / publish adapter via HumanController."""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any, Dict

from core.human_controller import HumanController, SecurityGateError
from .common import PublishResult, STUDIO_URLS, build_shot_path, parse_schedule_dt


async def _safe_click(loc: Any) -> None:
    """Scroll element into view and trigger a DOM click so narrow viewports never fail bounds checks."""
    await loc.evaluate("el => { el.scrollIntoView({block:'center', inline:'center'}); el.click(); }")


async def _first_visible(loc: Any) -> Any:
    """Return the first currently visible match from a Playwright Locator, or None."""
    cnt = await loc.count()
    for i in range(cnt):
        item = loc.nth(i)
        try:
            if await item.is_visible():
                return item
        except Exception:
            continue
    return None


async def _open_schedule_section(ctrl: HumanController, page: Any) -> Any:
    """Center, click, and verify expansion of the YouTube Studio Schedule date/time panel."""
    dp_trigger = page.locator("#datepicker-trigger").first
    try:
        if await dp_trigger.count() > 0 and await dp_trigger.is_visible():
            return dp_trigger
    except Exception:
        pass

    sched_candidates = page.locator("#second-container-expand-button, tp-yt-paper-radio-button#schedule-radio-button")
    sched_btn = (await _first_visible(sched_candidates)) or sched_candidates.first
    try:
        await sched_btn.evaluate("el => el.scrollIntoView({block:'center', inline:'center', behavior:'instant'})")
    except Exception:
        pass
    await ctrl.human_click(sched_btn, description="YouTube Schedule radio")
    await asyncio.sleep(0.8)

    try:
        await dp_trigger.wait_for(state="visible", timeout=3500)
        return dp_trigger
    except Exception:
        pass

    # Fallback if nested modal clipping swallowed pointer click: DOM-click both expand & radio controls.
    for sel in ("#second-container-expand-button", "tp-yt-paper-radio-button#schedule-radio-button"):
        ctrl.log(f"Schedule chưa mở -> thử DOM fallback ({sel})")
        fallback_loc = await _first_visible(page.locator(sel))
        if fallback_loc is not None:
            try:
                await _safe_click(fallback_loc)
                await asyncio.sleep(0.8)
                await dp_trigger.wait_for(state="visible", timeout=3000)
                return dp_trigger
            except Exception:
                continue

    await dp_trigger.wait_for(state="visible", timeout=10000)
    return dp_trigger


async def _advance_to_visibility(
    ctrl: HumanController,
    schedule_dt: Any,
    shot_path: Path,
    timeout_s: float = 45.0,
) -> None:
    """Poll-advance YouTube Studio wizard steps until the Visibility step appears."""
    page = ctrl.page
    if schedule_dt:
        vis_loc = page.locator("#second-container-expand-button, tp-yt-paper-radio-button#schedule-radio-button")
    else:
        vis_loc = page.locator(
            "tp-yt-paper-radio-button[name='PUBLIC'], "
            "tp-yt-paper-radio-button[name='UNLISTED'], "
            "tp-yt-paper-radio-button[name='PRIVATE']"
        )

    deadline = time.monotonic() + timeout_s
    clicks = 0
    while time.monotonic() < deadline:
        blocked = await ctrl.check_security_gate(shot_path)
        if blocked:
            raise SecurityGateError("youtube", blocked, str(shot_path))

        if await _first_visible(vis_loc) is not None:
            return

        limit_hit = await page.evaluate(
            """() => {
                const t = (document.body?.innerText || '').toLowerCase();
                return t.includes('daily upload limit reached') || t.includes('giới hạn tải lên hằng ngày');
            }"""
        )
        if limit_hit:
            ctrl.keep_page_open = True
            await ctrl.safe_screenshot(shot_path, full_page=False, timeout=10000)
            raise SecurityGateError(
                "youtube",
                "YouTube Studio báo 'Daily upload limit reached' — cần xác minh 1 lần (Verify) hoặc chờ 24 giờ.",
                str(shot_path),
            )

        nfk = page.locator("tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK']").first
        if await nfk.count() > 0:
            try:
                if await nfk.is_visible() and (await nfk.get_attribute("aria-checked")) != "true":
                    await _safe_click(nfk)
                    await asyncio.sleep(0.3)
            except Exception:
                pass

        nxt_host = page.locator("ytcp-button#next-button").first
        nxt_btn = page.locator("ytcp-button#next-button button").first
        btn = nxt_btn if await nxt_btn.count() > 0 else nxt_host

        btn_ready = False
        if await btn.count() > 0:
            try:
                host_disabled = False
                if await nxt_host.count() > 0:
                    host_disabled = (await nxt_host.get_attribute("disabled")) is not None or (
                        await nxt_host.get_attribute("aria-disabled")
                    ) == "true"
                btn_ready = (
                    await btn.is_visible()
                    and not await btn.is_disabled()
                    and (await btn.get_attribute("aria-disabled")) != "true"
                    and not host_disabled
                )
            except Exception:
                btn_ready = False

        if btn_ready:
            clicks += 1
            if clicks <= 3:
                try:
                    await ctrl.human_click(btn, description=f"YouTube Next step {clicks}")
                except Exception:
                    await _safe_click(btn)
            else:
                ctrl.log(f"YouTube Next step {clicks} (DOM fallback)")
                await _safe_click(btn)
            for _ in range(4):
                await asyncio.sleep(0.35)
                if await _first_visible(vis_loc) is not None:
                    return
        else:
            await asyncio.sleep(min(0.5, max(0.02, deadline - time.monotonic())))

    await ctrl.safe_screenshot(shot_path, full_page=False, timeout=10000)
    raise RuntimeError(f"YouTube Studio chưa chuyển sang bước Visibility sau {clicks} lần bấm Next.")


async def _dismiss_welcome(ctrl: HumanController) -> None:
    page = ctrl.page
    for _ in range(3):
        dlg = page.locator("ytcp-warm-welcome-dialog").first
        if await dlg.count() > 0 and await dlg.is_visible():
            b = dlg.locator("ytcp-button#dismiss-button button, button").last
            if await b.count() > 0:
                try:
                    await ctrl.human_click(b, description="dismiss YT welcome")
                except Exception:
                    await _safe_click(b)
                await asyncio.sleep(1.0)
                continue
        break


async def _resolve_channel_id(ctrl: HumanController, requested_channel_id: str | None = None) -> str | None:
    if requested_channel_id and requested_channel_id.strip():
        return requested_channel_id.strip()
    page = ctrl.page
    await page.goto(STUDIO_URLS["youtube"], wait_until="domcontentloaded", timeout=45000)
    for _ in range(20):
        m = re.search(r"/channel/(UC[^/?#]+)", page.url)
        if m:
            return m.group(1)
        if await ctrl.check_security_gate():
            return None
        await asyncio.sleep(0.5)
    return await page.evaluate(
        """() => {
            const a = document.querySelector('a[href*="/channel/UC"]');
            const m = a ? a.getAttribute('href').match(/\\/channel\\/(UC[^/?#]+)/) : null;
            return m ? m[1] : null;
        }"""
    )


def _format_yt_date(dt: Any) -> str:
    return f"{dt:%b} {dt.day}, {dt:%Y}"


def _format_yt_time(dt: Any, cur_val: str) -> str:
    if "AM" in cur_val.upper() or "PM" in cur_val.upper():
        h12 = dt.hour % 12 or 12
        ampm = "AM" if dt.hour < 12 else "PM"
        return f"{h12}:{dt.minute:02d} {ampm}"
    return f"{dt.hour:02d}:{dt.minute:02d}"


async def publish_youtube(
    context: Any,
    manifest: Dict[str, Any],
    mode: str,
    schedule_str: str | None,
    screenshot_dir: Path,
) -> PublishResult:
    ctrl = HumanController("youtube")
    folder_name = manifest.get("folder_name") or f"project_{manifest.get('project_id', 'x')}"
    shot_path = build_shot_path(screenshot_dir, folder_name, "youtube")
    video_path = Path(manifest["video_path"])
    if not video_path.is_file():
        raise FileNotFoundError(f"Không thấy video: {video_path}")

    schedule_dt = parse_schedule_dt(schedule_str, min_minutes_ahead=15)

    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        ctrl.log("Đang mở YouTube Studio...")
        requested_ch = (manifest.get("youtube_channel_id") or "").strip() or None
        ch_id = await _resolve_channel_id(ctrl, requested_ch)
        blocked = await ctrl.check_security_gate(shot_path)
        if blocked:
            raise SecurityGateError("youtube", blocked, str(shot_path))
        if not ch_id:
            await ctrl.safe_screenshot(shot_path, full_page=False, timeout=10000)
            raise RuntimeError("Không xác định được YouTube Channel ID (hãy kiểm tra đăng nhập kênh trên profile).")

        upload_url = f"{STUDIO_URLS['youtube']}/channel/{ch_id}/videos/upload?d=ud"
        await page.goto(upload_url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(3.5)
        await _dismiss_welcome(ctrl)

        blocked = await ctrl.check_security_gate(shot_path)
        if blocked:
            raise SecurityGateError("youtube", blocked, str(shot_path))

        f_in = page.locator("input[type='file'][name='Filedata'], input[type='file']")
        for _ in range(3):
            if await f_in.count() > 0:
                break
            create_btn = page.locator(
                "ytcp-button#create-icon button, ytcp-button#create-icon, "
                "ytcp-icon-button#upload-icon, #upload-icon, #create-icon, "
                "button[aria-label='Create'], button[aria-label='Tạo'], "
                "button[aria-label*='Upload' i], button[aria-label*='Tải video' i]"
            ).first
            if await create_btn.count() > 0 and await create_btn.is_visible():
                await ctrl.human_click(create_btn, description="YouTube Create/Upload button")
                await asyncio.sleep(1.0)
                up_item = page.locator("tp-yt-paper-item#text-item-0").first
                if await up_item.count() > 0 and await up_item.is_visible():
                    await ctrl.human_click(up_item, description="Upload videos item")
                    await asyncio.sleep(1.2)
            else:
                await asyncio.sleep(1.2)
            if await f_in.count() > 0:
                break

        await f_in.first.wait_for(state="attached", timeout=15000)
        await ctrl.human_upload_file(f_in, video_path)
        await asyncio.sleep(2.5)

        raw_title = (manifest.get("title") or "").strip()
        if "#shorts" not in raw_title.lower() and len(raw_title) <= 92:
            yt_title = f"{raw_title} #shorts".strip()
        else:
            yt_title = raw_title[:100]

        title_box = page.locator("#title-textarea div#textbox").first
        await title_box.wait_for(state="visible", timeout=45000)
        await ctrl.human_type(title_box, yt_title, clear_first=True, description="YouTube Title")

        desc_text = manifest.get("full_caption") or manifest.get("description") or ""
        if desc_text:
            desc_box = page.locator("#description-textarea div#textbox").first
            await ctrl.human_type(desc_box, desc_text[:5000], clear_first=True, description="YouTube Description")

        # Optional custom thumbnail if available
        thumb_path = manifest.get("thumbnail_path")
        if thumb_path and Path(thumb_path).is_file():
            thumb_in = page.locator("ytcp-thumbnail-uploader input#file-loader, input[type='file'][accept*='image']").first
            if await thumb_in.count() > 0:
                try:
                    await thumb_in.set_input_files(str(Path(thumb_path).resolve()))
                    ctrl.log(f"Đã nạp thumbnail: {Path(thumb_path).name}")
                    await asyncio.sleep(1.0)
                except Exception:
                    pass

        nfk = page.locator("tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK']").first
        if await nfk.count() > 0:
            await ctrl.human_click(nfk, description="Not made for kids")
            await ctrl.pause(0.3, 0.5)
            try:
                if (await nfk.get_attribute("aria-checked")) != "true":
                    await _safe_click(nfk)
                    await asyncio.sleep(0.3)
            except Exception:
                pass

        await _advance_to_visibility(ctrl, schedule_dt, shot_path, timeout_s=45.0)

        if schedule_dt:
            dp_trigger = await _open_schedule_section(ctrl, page)
            target_date_str = _format_yt_date(schedule_dt)
            if target_date_str not in (await dp_trigger.inner_text()):
                await ctrl.human_click(dp_trigger, description="YouTube Date picker")
                await asyncio.sleep(0.6)
                dp_input = page.locator("ytcp-date-picker tp-yt-paper-dialog input, ytcp-date-picker input").last
                await ctrl.human_type(dp_input, target_date_str, clear_first=True, description="YouTube Schedule Date")
                await page.keyboard.press("Enter")
                await asyncio.sleep(0.7)

            tp_in = page.locator("#time-of-day-container input").first
            await tp_in.wait_for(state="visible", timeout=10000)
            target_time_str = _format_yt_time(schedule_dt, await tp_in.input_value())
            await ctrl.human_type(tp_in, target_time_str, clear_first=True, description="YouTube Schedule Time")
            opt = (
                page.locator("ytcp-time-of-day-picker tp-yt-paper-item, #time-of-day-container tp-yt-paper-item")
                .filter(has_text=re.compile(rf"^{re.escape(target_time_str)}$", re.I))
                .first
            )
            if await opt.count() > 0 and await opt.is_visible():
                await ctrl.human_click(opt, description="YouTube time option")
            else:
                await page.keyboard.press("Enter")
            await asyncio.sleep(0.6)

            picked_dp = (await dp_trigger.inner_text()).strip()
            picked_tp = (await tp_in.input_value()).strip()
            ctrl.log(f"YT Schedule -> date='{picked_dp}', time='{picked_tp}' (target '{target_date_str}' '{target_time_str}')")
            if target_date_str not in picked_dp or target_time_str.split()[0] not in picked_tp:
                await ctrl.safe_screenshot(shot_path, full_page=False, timeout=10000)
                raise RuntimeError(
                    f"Lịch YouTube Studio không khớp: nhận '{picked_dp}' '{picked_tp}', mong đợi '{target_date_str}' '{target_time_str}'."
                )
        else:
            vis_map = {"private": "PRIVATE", "unlisted": "UNLISTED", "public": "PUBLIC"}
            vis = (manifest.get("youtube_visibility") or "public").strip().lower()
            rad_name = "PRIVATE" if mode == "draft" else vis_map.get(vis, "PUBLIC")
            v_rad = page.locator(f"tp-yt-paper-radio-button[name='{rad_name}']").first
            await v_rad.wait_for(state="visible", timeout=10000)
            await ctrl.human_click(v_rad, description=f"Visibility {rad_name}")
            await asyncio.sleep(0.5)

        done_btn = page.locator("ytcp-button#done-button button").first
        for _ in range(60):
            if not await done_btn.is_disabled():
                prog = await page.evaluate("() => (document.querySelector('ytcp-video-upload-progress')?.innerText || '')")
                if "Uploading" not in prog and "Đang tải lên" not in prog:
                    break
            await asyncio.sleep(2.0)

        await page.bring_to_front()
        await ctrl.safe_screenshot(shot_path, full_page=False, timeout=10000)

        if mode == "preview":
            ctrl.keep_page_open = True
            ctrl.log("YouTube Dry-run Preview hoàn tất (đã dừng trước nút Done).")
            return PublishResult(
                platform="youtube",
                status="preview_ready",
                mode=mode,
                message="Đã nạp YouTube Short, Title, Description & Thumbnail (dừng trước bước xuất bản).",
                screenshot=str(shot_path),
                scheduled_at=schedule_dt.strftime("%Y-%m-%d %H:%M") if schedule_dt else "",
            )

        if await done_btn.is_disabled():
            raise RuntimeError("Nút Done/Schedule của YouTube Studio đang bị khóa.")

        await ctrl.human_click(done_btn, description="YouTube Done / Schedule")
        confirmed = False
        for _ in range(30):
            await asyncio.sleep(1.5)
            blocked = await ctrl.check_security_gate(shot_path)
            if blocked:
                raise SecurityGateError("youtube", blocked, str(shot_path))
            share_dlg = page.locator("ytcp-video-share-dialog, ytcp-uploads-still-processing-dialog").first
            if await share_dlg.count() > 0 and await share_dlg.is_visible():
                confirmed = True
                close_b = share_dlg.locator("ytcp-button#close-button button, button[aria-label='Close']").last
                if await close_b.count() > 0:
                    await ctrl.human_click(close_b, description="close YT share dialog")
                    await asyncio.sleep(1.0)
                break
            up_open = page.locator("ytcp-uploads-dialog").first
            if await up_open.count() == 0 or not await up_open.is_visible():
                confirmed = True
                break

        if not confirmed:
            raise RuntimeError("Không thấy hộp thoại xác nhận hoàn tất từ YouTube Studio.")

        conf_shot = build_shot_path(screenshot_dir, folder_name, "youtube", "_confirmed")
        await ctrl.safe_screenshot(conf_shot, full_page=False, timeout=10000)
        if mode == "draft":
            status = "draft_saved"
            msg = "Đã lưu YouTube Short ở chế độ Riêng tư (Private/Draft)."
        elif schedule_dt:
            status = "scheduled"
            msg = "Đã lên lịch YouTube Short thành công."
        else:
            status = "published"
            msg = "Đã đăng YouTube Short công khai thành công."

        return PublishResult(
            platform="youtube",
            status=status,
            mode=mode,
            message=msg,
            screenshot=str(conf_shot),
            scheduled_at=schedule_dt.strftime("%Y-%m-%d %H:%M") if schedule_dt else "",
        )
    except SecurityGateError:
        raise
    except Exception:
        await ctrl.safe_screenshot(shot_path, full_page=False, timeout=10000)
        raise
    finally:
        await ctrl.close()


async def inspect_youtube(
    context: Any,
    screenshot_dir: Path,
    channel_id: str | None = None,
) -> Dict[str, Any]:
    """Inspect active YouTube Studio Shorts dashboard, resolve channel ID, and capture screenshot."""
    ctrl = HumanController("youtube")
    shot_path = build_shot_path(screenshot_dir, "inspect", "youtube")
    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        ch_id = await _resolve_channel_id(ctrl, channel_id)
        blocked = await ctrl.check_security_gate(shot_path)
        shorts_count = 0
        if ch_id and not blocked:
            shorts_url = f"{STUDIO_URLS['youtube']}/channel/{ch_id}/videos/short"
            await page.goto(shorts_url, wait_until="domcontentloaded", timeout=45000)
            try:
                await page.locator("ytcp-video-row, #empty-state").first.wait_for(state="visible", timeout=15000)
            except Exception:
                await asyncio.sleep(4.0)
            await _dismiss_welcome(ctrl)
            shot_path.parent.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(shot_path), full_page=False)
            shorts_count = await page.locator("ytcp-video-row").count()
        elif not blocked:
            shot_path.parent.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(shot_path), full_page=False)

        return {
            "platform": "youtube",
            "blocked": bool(blocked or not ch_id),
            "message": blocked
            or (
                f"YouTube Studio sẵn sàng (Channel: {ch_id}, Shorts: {shorts_count})."
                if ch_id
                else "Không tìm thấy kênh YouTube đang đăng nhập."
            ),
            "channel_id": ch_id or "",
            "shorts_count": shorts_count,
            "url": page.url,
            "title": await page.title(),
            "screenshot": str(shot_path),
        }
    finally:
        await ctrl.close()
