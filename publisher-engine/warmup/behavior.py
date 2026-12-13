"""Human-like browsing physics, log-normal dwell pacing, video watching, and security gate guards."""
from __future__ import annotations

import asyncio
import math
import random
from pathlib import Path
from typing import Any, Optional

from core.human_controller import HumanController
from scout.crawlers import _detect_captcha_on_page
from .models import ActionDecision, FeedItem, WarmupPlan


def _lognormal_between(lo: float, hi: float, median: Optional[float] = None) -> float:
    if hi <= lo:
        return max(0.2, lo)
    med = median if median is not None else (lo + (hi - lo) * 0.42)
    med = max(lo + 0.05, min(hi - 0.05, med))
    val = random.lognormvariate(math.log(med), 0.38)
    return max(lo, min(hi, val))


def sample_dwell_sec(decision: ActionDecision, item: FeedItem, plan: WarmupPlan) -> float:
    """Sample natural dwell duration using log-normal distributions."""
    if not decision.relevant:
        return round(_lognormal_between(1.4, 4.2, median=2.4), 2)

    if item.is_video:
        if item.video_duration_sec > 2.0:
            raw_target = item.video_duration_sec * decision.watch_ratio
            target = max(plan.min_watch_sec, min(plan.max_watch_sec, raw_target))
            # Occasionally replay a few seconds if it's a very strong match.
            if decision.score >= 82 and random.random() < 0.12:
                target = min(plan.max_watch_sec + 6.0, target + random.uniform(2.5, 5.5))
            return round(target, 2)
        return round(_lognormal_between(plan.min_watch_sec, plan.max_watch_sec), 2)

    return round(_lognormal_between(4.0, 11.5, median=6.8), 2)


class HumanBehavior:
    """Drives realistic reading, video watching, pointer drift, and scrolling via HumanController."""

    def __init__(self, ctrl: HumanController) -> None:
        self.ctrl = ctrl

    async def ensure_unblocked(self, screenshot_path: Optional[Path] = None) -> Optional[str]:
        """Never solve or bypass CAPTCHAs/login gates; return reason if manual intervention is needed."""
        gate = await self.ctrl.check_security_gate(screenshot_path=screenshot_path)
        if gate:
            return gate
        if self.ctrl.page is not None and await _detect_captcha_on_page(self.ctrl.page):
            self.ctrl.keep_page_open = True
            if screenshot_path:
                await self.ctrl.safe_screenshot(screenshot_path, full_page=False, timeout=8000)
            return "Phát hiện CAPTCHA / Verify — dừng tự động và giữ cửa sổ để xử lý thủ công."
        return None

    async def idle_pointer_drift(self) -> None:
        """Gently drift the virtual pointer around content areas so cursor never freezes unnaturally."""
        if not self.ctrl.motion or self.ctrl._is_mobile or self.ctrl.page is None:
            return
        try:
            vp = await self.ctrl.page.evaluate("() => ({ w: window.innerWidth || 1280, h: window.innerHeight || 800 })")
            w = float(vp.get("w") or 1280)
            h = float(vp.get("h") or 800)
            tx = random.uniform(w * 0.22, w * 0.72)
            ty = random.uniform(h * 0.24, h * 0.74)
            await self.ctrl._ensure_pointer()
            await self.ctrl.motion.glide_to(tx, ty, target_width=random.uniform(60.0, 180.0))
        except Exception:
            pass

    async def scroll_feed(self, distance_px: float = 540.0) -> None:
        """Scroll feed in 2-4 jittered wheel ticks (or touch swipes) with occasional micro-backtrack."""
        page = self.ctrl.page
        if page is None:
            return
        ticks = random.randint(2, 4)
        remaining = max(140.0, float(distance_px) * random.uniform(0.85, 1.18))
        for i in range(ticks):
            step = remaining / max(1, ticks - i) * random.uniform(0.78, 1.24)
            remaining = max(0.0, remaining - step)
            if self.ctrl.motion and not self.ctrl._is_mobile:
                await self.ctrl.motion.wheel(step)
            elif self.ctrl.motion and self.ctrl._is_mobile:
                await self.ctrl.motion.touch_swipe(
                    random.uniform(180, 260),
                    random.uniform(560, 640),
                    random.uniform(175, 255),
                    random.uniform(240, 320),
                    flick=(i == 0 and random.random() < 0.35),
                )
            else:
                await page.mouse.wheel(0, step)
            await asyncio.sleep(random.uniform(0.14, 0.38))

        # 12% chance of slight upward correction like re-reading a line.
        if random.random() < 0.12:
            back = random.uniform(75.0, 155.0)
            await asyncio.sleep(random.uniform(0.25, 0.55))
            if self.ctrl.motion and not self.ctrl._is_mobile:
                await self.ctrl.motion.wheel(-back)
            elif not self.ctrl._is_mobile:
                await page.mouse.wheel(0, -back)

    async def maybe_expand_caption(self, container_loc: Any) -> bool:
        """Expand truncated post text ('Xem thêm' / 'See more') when present."""
        if container_loc is None:
            return False
        try:
            btn = container_loc.locator(
                "button, [role='button'], a"
            ).filter(has_text=__import__("re").compile(r"^(Xem thêm|See more|More|\.\.\. more)$", __import__("re").I)).first
            if await btn.count() > 0 and await btn.is_visible():
                await self.ctrl.human_click(btn, timeout=3000, description="expand caption")
                await self.ctrl.pause(0.4, 0.9)
                return True
        except Exception:
            pass
        return False

    async def watch_or_read(self, item: FeedItem, target_sec: float, container_loc: Any = None) -> float:
        """Spend target_sec naturally watching video (tracking currentTime) or reading text."""
        page = self.ctrl.page
        if page is None or target_sec <= 0:
            return 0.0

        elapsed = 0.0
        last_video_t: Optional[float] = None
        if item.is_video and container_loc is not None:
            try:
                await container_loc.evaluate(
                    """el => {
                        const v = el.tagName === 'VIDEO' ? el : el.querySelector('video');
                        if (v) {
                            v.muted = true;
                            if (v.paused && v.readyState >= 2) {
                                v.play().catch(() => {});
                            }
                        }
                    }"""
                )
            except Exception:
                pass

        while elapsed < target_sec:
            if page.is_closed():
                break
            chunk = min(target_sec - elapsed, random.uniform(2.2, 4.3))
            await asyncio.sleep(chunk)
            elapsed += chunk

            if random.random() < 0.28:
                await self.idle_pointer_drift()

            # Check real <video> progress; if video naturally ended early, move on like a real viewer.
            if item.is_video and container_loc is not None and elapsed >= 5.0:
                try:
                    vinfo = await container_loc.evaluate(
                        """el => {
                            const v = el.tagName === 'VIDEO' ? el : el.querySelector('video');
                            if (!v) return null;
                            return { cur: Number(v.currentTime || 0), dur: Number(v.duration || 0), ended: Boolean(v.ended) };
                        }"""
                    )
                    if isinstance(vinfo, dict):
                        cur = float(vinfo.get("cur") or 0)
                        dur = float(vinfo.get("dur") or 0)
                        if vinfo.get("ended") or (dur > 3.0 and cur >= dur * 0.96):
                            break
                        if last_video_t is not None and dur > 3.0 and cur < last_video_t - 1.0:
                            # Looped back to 0: short-form loop completed once.
                            if elapsed >= min(target_sec * 0.8, 12.0):
                                break
                        last_video_t = cur
                except Exception:
                    pass
        return round(elapsed, 2)

    async def maybe_distraction_pause(self, step_index: int) -> None:
        """Insert occasional natural human pauses every 6-10 posts."""
        if step_index > 0 and step_index % random.randint(6, 9) == 0 and random.random() < 0.38:
            pause_s = random.uniform(4.5, 11.5)
            self.ctrl.log(f"Nghỉ tự nhiên {pause_s:.1f}s như người dùng thật...")
            await self.idle_pointer_drift()
            await asyncio.sleep(pause_s)
