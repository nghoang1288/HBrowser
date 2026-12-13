"""Instagram Reels (Meta Business Suite) upload, schedule & inspect adapter."""
from __future__ import annotations

import asyncio
from pathlib import Path
import re
from typing import Any, Dict, Optional

from core.human_controller import HumanController, SecurityGateError
from .common import PublishResult, build_shot_path, parse_schedule_dt
from .mbs_common import (
    MBS_ROOT,
    META_LOGIN_MARKERS,
    advance_mbs_steps,
    attach_video_and_caption,
    confirm_mbs_submission,
    dismiss_popups,
    resolve_page_id,
    safe_click,
    select_mbs_mode_and_wait_checks,
    shot,
)


async def _select_ig_only_target(
    ctrl: HumanController,
    fb_page_name: str,
    ig_handle: str,
    shot_path: Path,
) -> None:
    """Uncheck Facebook Page and assert ONLY target Instagram account is aria-selected='true'."""
    page = ctrl.page
    ig_clean = (ig_handle or "").strip().lstrip("@")
    if not ig_clean:
        raise RuntimeError(
            "Chưa cấu hình Instagram Handle (VD: leonidasecrets88). Hãy nhập Instagram Handle để đảm bảo chỉ đăng lên IG."
        )

    parts = [re.escape(ig_clean)]
    if fb_page_name and fb_page_name.strip():
        parts.append(re.escape(fb_page_name.strip()))

    sel = (
        page.locator("[role='combobox'], [aria-haspopup='listbox'], [role='button']")
        .filter(has_text=re.compile("|".join(parts), re.I))
        .first
    )
    if await sel.count() == 0:
        sel = page.locator("[role='combobox'], [aria-haspopup='listbox']").first

    await sel.wait_for(state="visible", timeout=20000)
    await safe_click(sel)
    await asyncio.sleep(1.2)

    opts = page.locator("[role='option']:visible")
    opt_count = await opts.count()
    if opt_count == 0:
        await shot(page, shot_path)
        raise RuntimeError("Không tìm thấy tùy chọn tài khoản trong menu 'Đăng lên / Post to' của Meta Business Suite.")

    found_ig = False
    for i in range(opt_count):
        opt = opts.nth(i)
        txt = ((await opt.inner_text()) or "").strip()
        is_sel = (await opt.get_attribute("aria-selected")) == "true"
        low = txt.lower()
        if ig_clean.lower() in low:
            found_ig = True
            if not is_sel:
                await safe_click(opt)
                await asyncio.sleep(0.5)
        elif is_sel:
            # Uncheck Facebook Page and any other non-target accounts to prevent cross-posting.
            await safe_click(opt)
            await asyncio.sleep(0.5)

    if not found_ig:
        await page.keyboard.press("Escape")
        await shot(page, shot_path)
        raise RuntimeError(f"Không tìm thấy tài khoản Instagram '{ig_clean}' trong mục 'Đăng lên / Post to'.")

    states: Dict[str, Optional[str]] = {}
    for i in range(await opts.count()):
        opt = opts.nth(i)
        label = ((await opt.inner_text()) or "").strip()
        states[label] = await opt.get_attribute("aria-selected")

    await page.keyboard.press("Escape")
    await asyncio.sleep(0.7)

    ig_ok = any(ig_clean.lower() in k.lower() and v == "true" for k, v in states.items())
    fb_off = all(v != "true" for k, v in states.items() if ig_clean.lower() not in k.lower())
    sel_txt = ((await sel.inner_text()) or "").lower()
    if not (ig_ok and fb_off and ig_clean.lower() in sel_txt):
        await shot(page, shot_path)
        raise RuntimeError(
            f"Safety abort: Xác minh chỉ chọn Instagram '{ig_clean}' thất bại (states={states}, selector={sel_txt!r})."
        )


async def publish_instagram(
    context: Any,
    manifest: Dict[str, Any],
    mode: str,
    schedule_str: str | None,
    screenshot_dir: Path,
) -> PublishResult:
    """Upload, preview, draft, or schedule an Instagram Reel via Meta Business Suite (IG-only)."""
    ctrl = HumanController("instagram")
    folder_name = manifest.get("folder_name") or f"project_{manifest.get('project_id', 'x')}"
    shot_path = build_shot_path(screenshot_dir, folder_name, "instagram")
    video_path = Path(manifest["video_path"]).resolve()
    if not video_path.is_file():
        raise FileNotFoundError(f"Không thấy video: {video_path}")

    ig_handle = (manifest.get("instagram_handle") or "").strip().lstrip("@")
    if not ig_handle:
        raise RuntimeError(
            "Thiếu Instagram Handle trong cấu hình hoặc manifest. Hãy nhập Instagram Handle (VD: leonidasecrets88)."
        )

    schedule_dt = parse_schedule_dt(schedule_str, min_minutes_ahead=20, max_days_ahead=29) if mode != "draft" else None
    req_page_id = (manifest.get("facebook_page_id") or "").strip() or None
    req_page_name = (manifest.get("facebook_page_name") or "").strip()

    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        ctrl.log(f"Đang mở Meta Business Suite Reels Composer (chỉ đăng Instagram @{ig_handle})...")
        page_id = await resolve_page_id(ctrl, req_page_id)
        blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=META_LOGIN_MARKERS)
        if blocked:
            raise SecurityGateError("instagram", blocked, str(shot_path))
        if not page_id:
            await shot(page, shot_path)
            raise RuntimeError(
                "Không xác định được Meta Business Suite Asset ID. Hãy nhập FB Page Asset ID liên kết Instagram."
            )

        composer_url = f"{MBS_ROOT}/reels_composer?asset_id={page_id}"
        await page.evaluate("() => { window.onbeforeunload = null; }")
        await page.goto(composer_url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(5.0)

        blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=META_LOGIN_MARKERS)
        if blocked:
            raise SecurityGateError("instagram", blocked, str(shot_path))

        await dismiss_popups(ctrl)
        await _select_ig_only_target(ctrl, req_page_name, ig_handle, shot_path)

        caption = manifest.get("full_caption") or manifest.get("title") or ""
        await attach_video_and_caption(ctrl, video_path, caption, max_len=2200)
        await advance_mbs_steps(ctrl, "instagram", video_path.name, shot_path)

        step3_ok = bool(
            await page.evaluate(
                "(ig) => (document.body?.innerText || '').toLowerCase().includes(ig.toLowerCase())",
                ig_handle,
            )
        )
        if not step3_ok:
            await shot(page, shot_path)
            raise RuntimeError(f"Safety abort: Bước 3 không hiển thị Instagram '@{ig_handle}'.")

        submit_rx = await select_mbs_mode_and_wait_checks(ctrl, mode, schedule_dt, shot_path)
        await shot(page, shot_path)

        if mode == "preview":
            ctrl.keep_page_open = True
            await page.evaluate("() => { window.onbeforeunload = null; }")
            ctrl.log("Instagram Reels Dry-run Preview hoàn tất (đã khóa chỉ IG, dừng trước nút Đăng/Lên lịch).")
            return PublishResult(
                platform="instagram",
                status="preview_ready",
                mode=mode,
                message=f"Đã nạp Instagram Reel (@{ig_handle}, asset_id={page_id}), dừng kiểm tra trước khi đăng.",
                screenshot=str(shot_path),
                scheduled_at=schedule_dt.strftime("%Y-%m-%d %H:%M") if schedule_dt else "",
            )

        await confirm_mbs_submission(ctrl, "instagram", video_path.name, submit_rx, shot_path)
        await asyncio.sleep(2.0)
        conf_shot = build_shot_path(screenshot_dir, folder_name, "instagram", "_confirmed")
        await shot(page, conf_shot)
        await page.evaluate("() => { window.onbeforeunload = null; }")

        if mode == "draft":
            status = "draft_saved"
            msg = f"Đã lưu bản nháp Instagram Reel (@{ig_handle}) trong Meta Business Suite."
        elif schedule_dt:
            status = "scheduled"
            msg = f"Đã lên lịch Instagram Reel (@{ig_handle}) trên Meta Business Suite thành công."
        else:
            status = "published"
            msg = f"Đã đăng Instagram Reel (@{ig_handle}) thành công."

        return PublishResult(
            platform="instagram",
            status=status,
            mode=mode,
            message=msg,
            screenshot=str(conf_shot),
            scheduled_at=schedule_dt.strftime("%Y-%m-%d %H:%M") if schedule_dt else "",
        )
    finally:
        await ctrl.close()


async def inspect_instagram(
    context: Any,
    screenshot_dir: Path,
    page_id: Optional[str] = None,
    ig_handle: Optional[str] = None,
) -> Dict[str, Any]:
    """Inspect Meta Business Suite Scheduled Posts and count Instagram Reels rows."""
    ctrl = HumanController("instagram")
    shot_path = build_shot_path(screenshot_dir, "inspect", "instagram")
    clean_handle = (ig_handle or "").strip().lstrip("@")
    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        resolved_id = await resolve_page_id(ctrl, page_id)
        blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=META_LOGIN_MARKERS)
        total_rows = 0
        ig_rows = 0
        if resolved_id and not blocked:
            await page.goto(
                f"{MBS_ROOT}/posts/scheduled_posts?asset_id={resolved_id}",
                wait_until="domcontentloaded",
                timeout=45000,
            )
            await asyncio.sleep(5.5)
            await dismiss_popups(ctrl)
            await shot(page, shot_path)
            counts = await page.evaluate(
                """(ig) => {
                    const rows = Array.from(document.querySelectorAll("div[role='row'], tr"));
                    const igCount = ig
                        ? rows.filter(r => (r.innerText || '').toLowerCase().includes(ig.toLowerCase())).length
                        : rows.length;
                    return { total: rows.length, igCount };
                }""",
                clean_handle,
            )
            total_rows = int(counts.get("total", 0))
            ig_rows = int(counts.get("igCount", 0))
        elif not blocked:
            await shot(page, shot_path)

        is_blocked = bool(blocked or not resolved_id)
        if blocked:
            msg = blocked
        elif not resolved_id:
            msg = "Không tìm thấy Meta Business Suite Asset ID (hãy kiểm tra đăng nhập Meta Business Suite)."
        elif clean_handle:
            msg = f"Instagram @{clean_handle} sẵn sàng (asset_id={resolved_id}, hàng IG hẹn lịch: {ig_rows}/{total_rows})."
        else:
            msg = f"Meta Business Suite sẵn sàng cho Instagram (asset_id={resolved_id}, tổng hàng hẹn: {total_rows})."

        return {
            "platform": "instagram",
            "blocked": is_blocked,
            "message": msg,
            "channel_id": resolved_id or "",
            "page_id": resolved_id or "",
            "ig_handle": clean_handle,
            "shorts_count": ig_rows,
            "total_rows": total_rows,
            "url": page.url,
            "title": await page.title(),
            "screenshot": str(shot_path),
        }
    finally:
        await ctrl.close()
