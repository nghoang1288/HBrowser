"""Facebook Feed, Reels & Search Seed warm-up skill plugin."""
from __future__ import annotations

import asyncio
import random
from typing import Any, List, Optional, Tuple
from urllib.parse import quote_plus

from core.human_controller import HumanController
from warmup.behavior import HumanBehavior
from warmup.models import FeedItem
from warmup.relevance import canonical_feed_item_id
from warmup.skills.base import BaseWarmupSkill, extract_hashtags, is_like_active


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
            q = quote_plus(seed_query.strip())
            url = f"https://www.facebook.com/search/posts/?q={q}"
            ctrl.log(f"Mở tìm kiếm Facebook theo từ khóa: '{seed_query}'")
        elif random.random() < 0.35:
            url = "https://www.facebook.com/reel/"
            ctrl.log("Mở Facebook Reels...")
        else:
            url = "https://www.facebook.com/"
            ctrl.log("Mở Facebook News Feed...")
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(random.uniform(3.5, 5.0))
        await behavior.scroll_feed(random.uniform(220.0, 360.0))
        await asyncio.sleep(random.uniform(0.8, 1.4))

    async def extract_visible_items(self, ctrl: HumanController) -> List[Tuple[FeedItem, Any]]:
        page = ctrl.page
        if page is None:
            return []

        rows = await page.evaluate(
            """() => {
                const vh = window.innerHeight || 800;
                const isReel = window.location.pathname.includes('/reel');
                const nodes = Array.from(document.querySelectorAll('[role="article"], [data-pagelet^="FeedUnit"]'));
                const list = nodes.length ? nodes : (isReel ? [document.body] : []);
                const out = [];
                for (let idx = 0; idx < list.length; idx++) {
                    const el = list[idx];
                    const r = el.getBoundingClientRect();
                    if (list.length > 1 && (r.bottom < 80 || r.top > vh - 60 || r.height < 120)) continue;
                    const msgNodes = Array.from(el.querySelectorAll('[data-ad-preview="message"], div[dir="auto"]'));
                    const text = msgNodes.map(n => (n.innerText || '').trim()).filter(Boolean).slice(0, 6).join(' ');
                    const authorEl = el.querySelector('h2 a, h3 a, h4 a, strong a, [role="link"] strong');
                    const author = authorEl ? (authorEl.innerText || '').trim() : '';
                    const linkEl = el.querySelector('a[href*="/posts/"], a[href*="/reel/"], a[href*="/videos/"], a[href*="story_fbid="]');
                    const url = (linkEl && linkEl.href) ? linkEl.href : window.location.href;
                    const videoEl = el.querySelector('video');
                    const dur = videoEl && Number.isFinite(videoEl.duration) ? Number(videoEl.duration) : 0;
                    const imgAlts = Array.from(el.querySelectorAll('img[alt]')).map(i => i.getAttribute('alt') || '').filter(a => a.length > 4).slice(0, 3).join(' ');
                    // Skip unhydrated skeleton placeholders.
                    if (!text && !videoEl && !imgAlts) continue;
                    const rawLower = (el.innerText || '').slice(0, 420).toLowerCase();
                    const sponsored = rawLower.includes('sponsored') || rawLower.includes('được tài trợ') || rawLower.includes('chơi ngay không cần tải') || Boolean(el.querySelector('a[aria-label*="Sponsored" i], a[aria-label*="Được tài trợ" i]'));
                    const likeBtn = el.querySelector('[aria-label="Like"], [aria-label="Thích"], [aria-label="Remove Like"], [aria-label="Bỏ thích"]');
                    let alreadyLiked = false;
                    if (likeBtn) {
                        const ap = (likeBtn.getAttribute('aria-pressed') || '').toLowerCase();
                        const al = (likeBtn.getAttribute('aria-label') || '').toLowerCase();
                        alreadyLiked = ap === 'true' || al.includes('remove like') || al.includes('bỏ thích') || al.includes('unlike');
                    }
                    el.setAttribute('data-hb-fb-idx', String(idx));
                    out.push({
                        idx,
                        url,
                        author: author.slice(0, 80),
                        text: text.slice(0, 700),
                        alt_text: imgAlts.slice(0, 220),
                        is_video: Boolean(videoEl) || isReel || url.includes('/reel/') || url.includes('/videos/'),
                        video_duration_sec: dur,
                        is_sponsored: sponsored,
                        already_liked: alreadyLiked,
                    });
                }
                return out.slice(0, 4);
            }"""
        )

        results: List[Tuple[FeedItem, Any]] = []
        for row in rows or []:
            txt = str(row.get("text") or "")
            author = str(row.get("author") or "")
            url = str(row.get("url") or "")
            raw_id = ""
            for marker in ("/posts/", "/reel/", "/videos/"):
                if marker in url:
                    raw_id = url.split(marker)[-1].split("?")[0].strip("/")
                    break
            item = FeedItem(
                item_id=canonical_feed_item_id("facebook", raw_id, author, txt),
                platform="facebook",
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
            loc = page.locator(f'[data-hb-fb-idx="{int(row["idx"])}"]').first
            results.append((item, loc))
        return results

    async def like_item(self, ctrl: HumanController, item: FeedItem, handle: Any) -> bool:
        if item.already_liked or handle is None:
            return False
        btn = handle.locator('[aria-label="Like"], [aria-label="Thích"]').first
        if await btn.count() == 0:
            return False
        if await is_like_active(btn):
            return False
        await ctrl.human_click(btn, timeout=5000, description="Facebook Like")
        await ctrl.pause(0.45, 1.0)
        return True

    async def advance_feed(self, ctrl: HumanController, behavior: HumanBehavior, mode: str) -> None:
        page = ctrl.page
        if page is None:
            return
        if "/reel" in (page.url or "") and ctrl.motion and not ctrl._is_mobile and random.random() < 0.6:
            await ctrl.motion.press_key("ArrowDown")
            await asyncio.sleep(random.uniform(1.0, 2.0))
        else:
            await behavior.scroll_feed(random.uniform(480.0, 780.0))
            await asyncio.sleep(random.uniform(0.9, 1.8))
