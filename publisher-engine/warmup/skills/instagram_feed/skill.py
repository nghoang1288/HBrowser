"""Instagram Feed, Reels & Hashtag Explore warm-up skill plugin."""
from __future__ import annotations

import asyncio
import random
import re
from typing import Any, List, Optional, Tuple
from urllib.parse import quote

from core.human_controller import HumanController
from warmup.behavior import HumanBehavior
from warmup.models import FeedItem
from warmup.relevance import canonical_feed_item_id, normalize_text
from warmup.skills.base import BaseWarmupSkill, extract_hashtags, is_like_active


def _pick_instagram_tag(seed_query: str) -> str:
    """Turn a multi-word seed like 'GTA 6 Vice City' into a high-volume IG tag like 'gta6'."""
    norm = normalize_text(seed_query)
    # Prefer compact alphanumeric hashtag tokens when short (e.g. 'gta6', 'vicecity')
    m = re.match(r"^([a-z]{2,12})\s*([0-9]{1,3})\b", norm)
    if m:
        return f"{m.group(1)}{m.group(2)}"
    parts = [re.sub(r"[^a-z0-9_]", "", p) for p in norm.split() if len(p) >= 2]
    if not parts:
        return ""
    if len(parts) >= 2 and len(parts[0] + parts[1]) <= 12:
        return parts[0] + parts[1]
    return parts[0]


class Skill(BaseWarmupSkill):
    async def open_feed(
        self,
        ctrl: HumanController,
        behavior: HumanBehavior,
        mode: str,
        seed_query: Optional[str] = None,
    ) -> None:
        page = ctrl.page
        assert page is not None
        if mode == "search_seed" and seed_query:
            tag = _pick_instagram_tag(seed_query)
            if tag:
                url = f"https://www.instagram.com/explore/tags/{quote(tag)}/"
            else:
                url = "https://www.instagram.com/explore/"
            ctrl.log(f"Mở Instagram Explore tag: #{tag or seed_query}")
        elif random.random() < 0.45:
            url = "https://www.instagram.com/reels/"
            ctrl.log("Mở Instagram Reels...")
        else:
            url = "https://www.instagram.com/"
            ctrl.log("Mở Instagram Home Feed...")
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(random.uniform(3.0, 4.5))

        for txt in ("Not Now", "Lúc khác", "Allow all cookies", "Cho phép tất cả cookie"):
            try:
                btn = page.get_by_role("button", name=txt, exact=True).first
                if await btn.count() > 0 and await btn.is_visible():
                    await ctrl.human_click(btn, timeout=2500, description=f"dismiss '{txt}'")
                    await asyncio.sleep(0.5)
                    break
            except Exception:
                continue

        if "/explore/tags/" in (page.url or ""):
            tile = page.locator('a[href*="/p/"], a[href*="/reel/"]').first
            opened = False
            try:
                if await tile.count() > 0 and await tile.is_visible():
                    await ctrl.human_click(tile, timeout=5000, description="open Instagram tag post")
                    await asyncio.sleep(random.uniform(2.0, 3.2))
                    opened = True
            except Exception:
                opened = False
            if not opened:
                ctrl.log("Tag Explore chưa có bài khả dụng — chuyển sang Instagram Reels...")
                await page.goto("https://www.instagram.com/reels/", wait_until="domcontentloaded", timeout=40000)
                await asyncio.sleep(random.uniform(2.8, 4.0))

    async def extract_visible_items(self, ctrl: HumanController) -> List[Tuple[FeedItem, Any]]:
        page = ctrl.page
        if page is None:
            return []

        rows = await page.evaluate(
            """() => {
                const vh = window.innerHeight || 800;
                const isReels = window.location.pathname.includes('/reels');
                const dlg = document.querySelector('[role="dialog"]');
                const articles = Array.from(document.querySelectorAll('article'));
                const list = dlg ? [dlg] : (articles.length ? articles : (isReels ? [document.body] : []));
                const out = [];
                for (let idx = 0; idx < list.length; idx++) {
                    const el = list[idx];
                    const r = el.getBoundingClientRect();
                    if (!dlg && list.length > 1 && (r.bottom < 80 || r.top > vh - 60)) continue;
                    const authorEl = el.querySelector('header a, a[href^="/"][role="link"] span');
                    const author = authorEl ? (authorEl.innerText || '').trim() : '';
                    const linkEl = el.querySelector('a[href*="/p/"], a[href*="/reel/"]');
                    const url = (linkEl && linkEl.href) ? linkEl.href : window.location.href;
                    const textParts = Array.from(el.querySelectorAll('h1, span[dir="auto"], div[dir="auto"]'))
                        .map(n => (n.innerText || '').trim())
                        .filter(t => t.length > 3);
                    const text = Array.from(new Set(textParts)).slice(0, 6).join(' ');
                    const imgAlts = Array.from(el.querySelectorAll('img[alt]'))
                        .map(i => i.getAttribute('alt') || '')
                        .filter(a => a.length > 5 && !a.toLowerCase().includes('profile picture'))
                        .slice(0, 2)
                        .join(' ');
                    const videoEl = el.querySelector('video');
                    const dur = videoEl && Number.isFinite(videoEl.duration) ? Number(videoEl.duration) : 0;
                    const low = (el.innerText || '').slice(0, 260).toLowerCase();
                    const sponsored = low.includes('sponsored') || low.includes('được tài trợ') || low.includes('paid partnership');
                    const unlikeBtn = el.querySelector('[aria-label="Unlike"], [aria-label="Bỏ thích"]');
                    const likeSvg = el.querySelector('svg[aria-label="Unlike"], svg[aria-label="Bỏ thích"]');
                    const alreadyLiked = Boolean(unlikeBtn || likeSvg);
                    el.setAttribute('data-hb-ig-idx', String(idx));
                    out.push({
                        idx,
                        url,
                        author: author.slice(0, 80),
                        text: text.slice(0, 650),
                        alt_text: imgAlts.slice(0, 220),
                        is_video: Boolean(videoEl) || isReels || url.includes('/reel/'),
                        video_duration_sec: dur,
                        is_sponsored: sponsored,
                        already_liked: alreadyLiked,
                    });
                }
                return out.slice(0, 3);
            }"""
        )

        results: List[Tuple[FeedItem, Any]] = []
        for row in rows or []:
            txt = str(row.get("text") or "")
            author = str(row.get("author") or "")
            url = str(row.get("url") or "")
            raw_id = ""
            for marker in ("/p/", "/reel/"):
                if marker in url:
                    raw_id = url.split(marker)[-1].split("?")[0].strip("/")
                    break
            item = FeedItem(
                item_id=canonical_feed_item_id("instagram", raw_id, author, txt),
                platform="instagram",
                author=author,
                text=txt,
                hashtags=extract_hashtags(txt),
                alt_text=str(row.get("alt_text") or ""),
                is_video=bool(row.get("is_video", False)),
                video_duration_sec=float(row.get("video_duration_sec") or 0.0),
                is_sponsored=bool(row.get("is_sponsored", False)),
                already_liked=bool(row.get("already_liked", False)),
                url=url,
            )
            loc = page.locator(f'[data-hb-ig-idx="{int(row["idx"])}"]').first
            results.append((item, loc))
        return results

    async def like_item(self, ctrl: HumanController, item: FeedItem, handle: Any) -> bool:
        if item.already_liked or handle is None:
            return False
        btn = handle.locator(
            'button:has(svg[aria-label="Like"]), button:has(svg[aria-label="Thích"]), '
            '[role="button"]:has(svg[aria-label="Like"]), [role="button"]:has(svg[aria-label="Thích"]), '
            '[aria-label="Like"], [aria-label="Thích"]'
        ).first
        if await btn.count() == 0:
            return False
        if await is_like_active(btn):
            return False
        await ctrl.human_click(btn, timeout=5000, description="Instagram Like")
        await ctrl.pause(0.45, 0.95)
        return True

    async def advance_feed(self, ctrl: HumanController, behavior: HumanBehavior, mode: str) -> None:
        page = ctrl.page
        if page is None:
            return
        if "/explore/" in (page.url or "") or "/p/" in (page.url or ""):
            next_btn = page.locator('button:has(svg[aria-label="Next"]), button:has(svg[aria-label="Tiếp"])').first
            try:
                if await next_btn.count() > 0 and await next_btn.is_visible():
                    await ctrl.human_click(next_btn, timeout=3500, description="Instagram next post")
                    await asyncio.sleep(random.uniform(1.0, 2.0))
                    return
            except Exception:
                pass
        if "/reels" in (page.url or "") and ctrl.motion and not ctrl._is_mobile and random.random() < 0.6:
            await ctrl.motion.press_key("ArrowDown")
            await asyncio.sleep(random.uniform(1.0, 2.0))
        else:
            await behavior.scroll_feed(random.uniform(500.0, 780.0))
            await asyncio.sleep(random.uniform(0.9, 1.8))
