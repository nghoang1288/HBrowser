"""X (Twitter) video post adapter via HumanController."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Dict

from core.human_controller import HumanController, SecurityGateError
from .common import PublishResult, STUDIO_URLS, build_shot_path, clamp_caption


async def publish_x(
    context: Any,
    manifest: Dict[str, Any],
    mode: str,
    schedule_str: str | None,
    screenshot_dir: Path,
) -> PublishResult:
    ctrl = HumanController("x")
    folder_name = manifest.get("folder_name") or f"project_{manifest.get('project_id', 'x')}"
    shot_path = build_shot_path(screenshot_dir, folder_name, "x")
    video_path = Path(manifest["video_path"])
    if not video_path.is_file():
        raise FileNotFoundError(f"Không thấy video: {video_path}")

    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        ctrl.log("Đang mở X (Twitter) Composer...")
        await page.goto(STUDIO_URLS["x"], wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(3.5)

        blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=("/i/flow/login",))
        if blocked:
            raise SecurityGateError("x", blocked, str(shot_path))

        title = (manifest.get("title") or "").strip()
        tags = " ".join(manifest.get("hashtags") or [])
        post_text = clamp_caption(f"{title}\n\n{tags}".strip() or manifest.get("full_caption", ""), 275)

        file_in = page.locator("input[data-testid='fileInput'], input[type='file']")
        await ctrl.human_upload_file(file_in, video_path)

        textarea = page.locator("div[data-testid='tweetTextarea_0'], div[role='textbox'][contenteditable='true']").first
        await ctrl.human_type(textarea, post_text, clear_first=True, description="X post text")

        ctrl.log("Đang chờ X xử lý upload video...")
        post_btn = page.locator("[data-testid='tweetButton'], [data-testid='tweetButtonInline']").first
        deadline = time.time() + 180
        while time.time() < deadline:
            blocked = await ctrl.check_security_gate(shot_path, extra_login_markers=("/i/flow/login",))
            if blocked:
                raise SecurityGateError("x", blocked, str(shot_path))
            if await post_btn.count() > 0:
                disabled = await post_btn.get_attribute("aria-disabled")
                has_video = await page.locator("[data-testid='attachments'] video, video").count() > 0
                if has_video and disabled != "true":
                    break
            await asyncio.sleep(2.0)

        await page.screenshot(path=str(shot_path), full_page=False)

        if mode in ("preview", "draft"):
            ctrl.log("X Dry-run Preview hoàn tất (dừng trước nút Post).")
            return PublishResult(
                platform="x",
                status="preview_ready",
                mode=mode,
                message="Đã nạp video & tweet trên X (dừng kiểm tra trước khi đăng).",
                screenshot=str(shot_path),
            )

        await ctrl.human_click(post_btn, description="X Post button")
        await asyncio.sleep(4.5)

        conf_shot = build_shot_path(screenshot_dir, folder_name, "x", "_confirmed")
        await page.screenshot(path=str(conf_shot), full_page=False)
        return PublishResult(
            platform="x",
            status="published",
            mode=mode,
            message="Đã đăng video lên X thành công.",
            screenshot=str(conf_shot),
        )
    finally:
        await ctrl.close()
