"""Threads Feed & Search Seed warm-up skill plugin."""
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
            url = f"https://www.threads.com/search?q={q}&serp_type=default"
            ctrl.log(f"Mở tìm kiếm Threads theo từ khóa: '{seed_query}'")
        else:
            url = "https://www.threads.com/"
            ctrl.log("Mở Threads Home Feed...")
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(random.uniform(2.5, 4.0))

    async def extract_visible_items(self, ctrl: HumanController) -> List[Tuple[FeedItem, Any]]:
        page = ctrl.page
        if page is None:
            return []

        rows = await page.evaluate(
            """() => {
                const vh = window.innerHeight || 800;
                const nodes = Array.from(document.querySelectorAll('[data-pressable-container="true"]'));
                const out = [];
                for (let idx = 0; idx < nodes.length; idx++) {
                    const el = nodes[idx];
                    const r = el.getBoundingClientRect();
                    if (r.bottom < 70 || r.top > vh - 60 || r.height < 80) continue;
                    const authorEl = el.querySelector('a[href^="/@"]');
                    const author = authorEl ? (authorEl.innerText || authorEl.getAttribute('href') || '').trim() : '';
                    const linkEl = el.querySelector('a[href*="/post/"]');
                    const url = (linkEl && linkEl.href) ? linkEl.href : window.location.href;
                    const textParts = Array.from(el.querySelectorAll('span[dir="auto"], div[dir="auto"]'))
                        .map(n => (n.innerText || '').trim())
                        .filter(t => t.length > 2 && t !== author);
                    const text = Array.from(new Set(textParts)).slice(0, 6).join(' ');
                    const imgAlts = Array.from(el.querySelectorAll('img[alt]'))
                        .map(i => i.getAttribute('alt') || '')
                        .filter(a => a.length > 5 && !a.toLowerCase().includes('profile picture'))
                        .slice(0, 2)
                        .join(' ');
                    const videoEl = el.querySelector('video');
                    const dur = videoEl && Number.isFinite(videoEl.duration) ? Number(videoEl.duration) : 0;
                    const low = (el.innerText || '').slice(0, 200).toLowerCase();
                    const sponsored = low.includes('sponsored') || low.includes('được tài trợ');
                    const unlikeNode = el.querySelector('[aria-label="Unlike"], [aria-label="Bỏ thích"], svg[aria-label="Unlike"], svg[aria-label="Bỏ thích"]');
                    el.setAttribute('data-hb-th-idx', String(idx));
                    out.push({
                        idx,
                        url,
                        author: author.slice(0, 80),
                        text: text.slice(0, 650),
                        alt_text: imgAlts.slice(0, 200),
                        is_video: Boolean(videoEl),
                        video_duration_sec: dur,
                        is_sponsored: sponsored,
                        already_liked: Boolean(unlikeNode),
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
            if "/post/" in url:
                raw_id = url.split("/post/")[-1].split("?")[0].strip("/")
            item = FeedItem(
                item_id=canonical_feed_item_id("threads", raw_id, author, txt),
                platform="threads",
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
            loc = page.locator(f'[data-hb-th-idx="{int(row["idx"])}"]').first
            results.append((item, loc))
        return results

    async def like_item(self, ctrl: HumanController, item: FeedItem, handle: Any) -> bool:
        if item.already_liked or handle is None:
            return False
        btn = handle.locator(
            '[role="button"]:has(svg[aria-label="Like"]), [role="button"]:has(svg[aria-label="Thích"]), '
            'button:has(svg[aria-label="Like"]), button:has(svg[aria-label="Thích"]), '
            '[aria-label="Like"], [aria-label="Thích"]'
        ).first
        if await btn.count() == 0:
            return False
        if await is_like_active(btn):
            return False
        await ctrl.human_click(btn, timeout=5000, description="Threads Like")
        await ctrl.pause(0.4, 0.9)
        return True

    async def advance_feed(self, ctrl: HumanController, behavior: HumanBehavior, mode: str) -> None:
        await behavior.scroll_feed(random.uniform(440.0, 720.0))
        await asyncio.sleep(random.uniform(0.8, 1.6))
