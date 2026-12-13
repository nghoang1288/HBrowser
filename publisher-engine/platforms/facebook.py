"""Facebook Page Reels (Meta Business Suite) upload, schedule & inspect adapter."""
from __future__ import annotations

import asyncio
from pathlib import Path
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
    select_mbs_mode_and_wait_checks,
    shot,
)


async def _ensure_page_identity(
    page: Any,
    target_page_name: Optional[str],
    target_page_id: Optional[str],
    shot_path: Optional[Path] = None,
) -> None:
    """Strict safety guard: ensure active MBS asset_id and composer Page name match target Page."""
    if target_page_id and f"asset_id={target_page_id}" not in page.url:
        if shot_path:
            await shot(page, shot_path)
        raise RuntimeError(f"Safety abort: URL '{page.url}' không khớp asset_id={target_page_id}.")
    if target_page_name and target_page_name.strip():
        body_ok = await page.evaluate(
            "(name) => (document.body?.innerText || '').toLowerCase().includes(name.toLowerCase())",
            target_page_name.strip(),
        )
        if not body_ok:
            if shot_path:
                await shot(page, shot_path)
            raise RuntimeError(
                f"Safety abort: Trang Meta Business Suite hiện tại không hiển thị '{target_page_name}'."
            )


async def publish_facebook(
    context: Any,
    manifest: Dict[str, Any],
    mode: str,
    schedule_str: str | None,
    screenshot_dir: Path,
) -> PublishResult:
    """Upload, preview, draft, or schedule a Facebook Page Reel via Meta Business Suite."""
    ctrl = HumanController("facebook")
    folder_name = manifest.get("folder_name") or f"project_{manifest.get('project_id', 'x')}"
    shot_path = build_shot_path(screenshot_dir, folder_name, "facebook")
    video_path = Path(manifest["video_path"]).resolve()
    if not video_path.is_file():
        raise FileNotFoundError(f"Không thấy video: {video_path}")

    schedule_dt = parse_schedule_dt(schedule_str, min_minutes_ahead=20, max_days_ahead=29) if mode != "draft" else None
    req_page_id = (manifest.get("facebook_page_id") or "").strip() or None
    req_page_name = (manifest.get("facebook_page_name") or "").strip() or None

    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        ctrl.log("Đang kết nối Meta Business Suite (Reels Composer)...")
        page_id = await resolve_page_id(ctrl, req_page_id)
        blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=META_LOGIN_MARKERS)
        if blocked:
            raise SecurityGateError("facebook", blocked, str(shot_path))
        if not page_id:
            await shot(page, shot_path)
            raise RuntimeError(
                "Không xác định được Facebook Page Asset ID (asset_id) trên Meta Business Suite. Hãy nhập Asset ID của Fanpage trong cấu hình."
            )

        composer_url = f"{MBS_ROOT}/reels_composer?asset_id={page_id}"
        await page.evaluate("() => { window.onbeforeunload = null; }")
        await page.goto(composer_url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(5.0)

        blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=META_LOGIN_MARKERS)
        if blocked:
            raise SecurityGateError("facebook", blocked, str(shot_path))

        await dismiss_popups(ctrl)
        await _ensure_page_identity(page, req_page_name, page_id, shot_path)

        caption = manifest.get("full_caption") or manifest.get("title") or ""
        await attach_video_and_caption(ctrl, video_path, caption, max_len=2200)
        await advance_mbs_steps(ctrl, "facebook", video_path.name, shot_path)

        submit_rx = await select_mbs_mode_and_wait_checks(ctrl, mode, schedule_dt, shot_path)
        await shot(page, shot_path)

        if mode == "preview":
            ctrl.keep_page_open = True
            await page.evaluate("() => { window.onbeforeunload = null; }")
            ctrl.log("Facebook Reels Dry-run Preview hoàn tất (đã dừng trước nút Chia sẻ / Lên lịch).")
            return PublishResult(
                platform="facebook",
                status="preview_ready",
                mode=mode,
                message=f"Đã nạp Facebook Reel (asset_id={page_id}), điền mô tả/lịch xong (dừng kiểm tra trước khi đăng).",
                screenshot=str(shot_path),
                scheduled_at=schedule_dt.strftime("%Y-%m-%d %H:%M") if schedule_dt else "",
            )

        await confirm_mbs_submission(ctrl, "facebook", video_path.name, submit_rx, shot_path)
        await asyncio.sleep(2.0)
        conf_shot = build_shot_path(screenshot_dir, folder_name, "facebook", "_confirmed")
        await shot(page, conf_shot)
        await page.evaluate("() => { window.onbeforeunload = null; }")

        if mode == "draft":
            status = "draft_saved"
            msg = "Đã lưu bản nháp Facebook Page Reel trong Meta Business Suite."
        elif schedule_dt:
            status = "scheduled"
            msg = "Đã lên lịch Facebook Page Reel trên Meta Business Suite thành công."
        else:
            status = "published"
            msg = "Đã đăng Facebook Page Reel trên Meta Business Suite thành công."

        return PublishResult(
            platform="facebook",
            status=status,
            mode=mode,
            message=msg,
            screenshot=str(conf_shot),
            scheduled_at=schedule_dt.strftime("%Y-%m-%d %H:%M") if schedule_dt else "",
        )
    finally:
        await ctrl.close()


async def inspect_facebook(
    context: Any,
    screenshot_dir: Path,
    page_id: Optional[str] = None,
    page_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Inspect Meta Business Suite Scheduled Posts for the target Fanpage and capture screenshot."""
    ctrl = HumanController("facebook")
    shot_path = build_shot_path(screenshot_dir, "inspect", "facebook")
    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        resolved_id = await resolve_page_id(ctrl, page_id)
        blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=META_LOGIN_MARKERS)
        row_elements = 0
        identity_ok = True
        if resolved_id and not blocked:
            await page.goto(
                f"{MBS_ROOT}/posts/scheduled_posts?asset_id={resolved_id}",
                wait_until="domcontentloaded",
                timeout=45000,
            )
            await asyncio.sleep(5.5)
            await dismiss_popups(ctrl)
            await shot(page, shot_path)
            row_elements = int(
                await page.evaluate("() => document.querySelectorAll(\"div[role='row'], tr\").length")
            )
            if page_name and page_name.strip():
                identity_ok = bool(
                    await page.evaluate(
                        "(name) => (document.body?.innerText || '').toLowerCase().includes(name.toLowerCase())",
                        page_name.strip(),
                    )
                )
        elif not blocked:
            await shot(page, shot_path)

        is_blocked = bool(blocked or not resolved_id or not identity_ok)
        if blocked:
            msg = blocked
        elif not resolved_id:
            msg = "Không tìm thấy Facebook Page Asset ID (hãy kiểm tra đăng nhập Meta Business Suite)."
        elif not identity_ok:
            msg = f"Cảnh báo: asset_id={resolved_id} không hiển thị tên Fanpage '{page_name}'."
        else:
            msg = f"Meta Business Suite sẵn sàng (asset_id={resolved_id}, hàng bài hẹn: {row_elements})."

        return {
            "platform": "facebook",
            "blocked": is_blocked,
            "message": msg,
            "channel_id": resolved_id or "",
            "page_id": resolved_id or "",
            "page_name": page_name or "",
            "shorts_count": row_elements,
            "url": page.url,
            "title": await page.title(),
            "screenshot": str(shot_path),
        }
    finally:
        await ctrl.close()
