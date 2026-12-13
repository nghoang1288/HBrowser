"""TikTok For You & Search Seed warm-up skill plugin."""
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
            url = f"https://www.tiktok.com/search/video?q={q}"
            ctrl.log(f"Mở tìm kiếm TikTok theo từ khóa: '{seed_query}'")
            await page.goto(url, wait_until="domcontentloaded", timeout=40000)
            await asyncio.sleep(random.uniform(3.2, 4.6))
        else:
            ctrl.log("Mở TikTok For You (FYP)...")
            await page.goto("https://www.tiktok.com/foryou", wait_until="domcontentloaded", timeout=40000)
            await asyncio.sleep(random.uniform(4.2, 5.5))

        for txt in ("Accept all", "Chấp nhận tất cả", "Not now", "Để sau", "Continue as guest"):
            try:
                btn = page.get_by_role("button", name=txt, exact=True).first
                if await btn.count() > 0 and await btn.is_visible():
                    await ctrl.human_click(btn, timeout=2500, description=f"dismiss '{txt}'")
                    await asyncio.sleep(0.5)
                    break
            except Exception:
                continue

    async def extract_visible_items(self, ctrl: HumanController) -> List[Tuple[FeedItem, Any]]:
        page = ctrl.page
        if page is None:
            return []

        rows = await page.evaluate(
            """() => {
                const vh = window.innerHeight || 800;
                const onSearchGrid = window.location.pathname.includes('/search') &&
                    !document.querySelector('[data-e2e="browse-video"], [data-e2e="browse-video-desc"]');

                if (onSearchGrid) {
                    const descs = Array.from(document.querySelectorAll('div[data-e2e="search-card-desc"]'));
                    const cards = descs.length ? descs.map(d => d.parentElement || d) : Array.from(document.querySelectorAll('[data-e2e="search_video-item"]'));
                    const out = [];
                    for (let idx = 0; idx < cards.length; idx++) {
                        const el = cards[idx];
                        const r = el.getBoundingClientRect();
                        if (r.height < 24 || r.bottom < 30 || r.top > vh - 20) continue;
                        const descEl = el.matches('[data-e2e="search-card-desc"]') ? el : el.querySelector('[data-e2e="search-card-desc"]');
                        const authorEl = el.querySelector('[data-e2e="search-card-user-unique-id"], a[href^="/@"]');
                        const linkEl = el.querySelector('a[href*="/video/"]') || (el.parentElement && el.parentElement.querySelector('a[href*="/video/"]'));
                        const txt = (descEl ? descEl.innerText : (el.innerText || '').slice(0, 420)) || '';
                        if (!txt.trim()) continue;
                        const author = authorEl ? (authorEl.innerText || authorEl.getAttribute('href') || '').trim() : '';
                        const url = (linkEl && linkEl.href) ? linkEl.href : window.location.href;
                        el.setAttribute('data-hb-warmup-idx', String(idx));
                        out.push({
                            idx,
                            url,
                            author: author.slice(0, 80),
                            text: txt.trim().slice(0, 600),
                            is_video: true,
                            video_duration_sec: 20,
                            is_sponsored: false,
                            already_liked: false,
                        });
                    }
                    return out.slice(0, 4);
                }

                // FYP / Browse modal: TikTok mounts metadata/buttons inside anchoring-player-column / anchoring-chrome-host.
                const modal = document.querySelector('[data-e2e="browse-video"]');
                if (modal) {
                    const descEl = document.querySelector('[data-e2e="browse-video-desc"]');
                    const authorEl = document.querySelector('[data-e2e="browse-username"], a[href^="/@"]');
                    const videoEl = modal.querySelector('video') || document.querySelector('video');
                    const likeEl = document.querySelector('[data-e2e="browse-like-icon"], [data-e2e="like-icon"]');
                    const txt = (descEl ? descEl.innerText : '').trim();
                    const author = authorEl ? (authorEl.innerText || '').trim() : '';
                    const dur = videoEl && Number.isFinite(videoEl.duration) ? Number(videoEl.duration) : 0;
                    let alreadyLiked = false;
                    if (likeEl) {
                        const btn = likeEl.closest('button, [role="button"]') || likeEl;
                        const ap = (btn.getAttribute && btn.getAttribute('aria-pressed')) || '';
                        const svg = likeEl.querySelector ? (likeEl.tagName === 'SVG' ? likeEl : likeEl.querySelector('svg')) : null;
                        const fill = svg ? (svg.getAttribute('fill') || getComputedStyle(svg).fill || '').toLowerCase() : '';
                        alreadyLiked = ap === 'true' || fill.includes('254, 44, 85') || fill === '#fe2c55';
                    }
                    modal.setAttribute('data-hb-warmup-idx', '0');
                    return [{
                        idx: 0,
                        url: window.location.href,
                        author: author.slice(0, 80),
                        text: txt.slice(0, 600),
                        is_video: true,
                        video_duration_sec: dur,
                        is_sponsored: false,
                        already_liked: alreadyLiked,
                    }];
                }

                // FYP stream: find active article in viewport and pair with anchoring-chrome-host overlay.
                const arts = Array.from(document.querySelectorAll('[data-e2e="recommend-list-item-container"]'));
                let activeArt = null;
                for (const a of arts) {
                    const r = a.getBoundingClientRect();
                    if (r.height > 80 && r.top >= -100 && r.top < vh * 0.6) {
                        activeArt = a;
                        break;
                    }
                }
                const host = document.querySelector('[data-e2e="anchoring-player-column"]') || document.querySelector('[data-e2e="anchoring-chrome-host"]') || activeArt;
                if (!host) return [];
                if (host.querySelector('[data-e2e="anchoring-live-frame"]') || (activeArt && activeArt.querySelector('[data-e2e="anchoring-live-frame"]'))) {
                    // Mark LIVE stream so caller skips quickly without wasting time.
                    host.setAttribute('data-hb-warmup-idx', '0');
                    return [{
                        idx: 0,
                        url: window.location.href + '#live_' + Math.round((activeArt || host).getBoundingClientRect().top),
                        author: 'LIVE',
                        text: 'Sponsored LIVE stream',
                        is_video: true,
                        video_duration_sec: 0,
                        is_sponsored: true,
                        already_liked: true,
                    }];
                }

                const descEl = host.querySelector('[data-e2e="video-desc"]') || document.querySelector('[data-e2e="video-desc"]');
                const authorEl = host.querySelector('[data-e2e="video-author-uniqueid"], a[href^="/@"]') || document.querySelector('[data-e2e="video-author-uniqueid"]');
                const videoEl = (activeArt && activeArt.querySelector('video')) || host.querySelector('video') || document.querySelector('video');
                const chromeText = (host.innerText || '').replace(/\\s+/g, ' ').trim();
                const txt = (descEl ? descEl.innerText : chromeText).trim();
                const author = authorEl ? (authorEl.innerText || authorEl.getAttribute('href') || '').trim() : '';
                const dur = videoEl && Number.isFinite(videoEl.duration) ? Number(videoEl.duration) : 0;
                const vSrc = videoEl ? (videoEl.currentSrc || videoEl.getAttribute('src') || '') : '';
                const likeEl = host.querySelector('[data-e2e="like-icon"]') || document.querySelector('[data-e2e="like-icon"]');
                let alreadyLiked = false;
                if (likeEl) {
                    const btn = likeEl.closest('button, [role="button"]') || likeEl;
                    const ap = (btn.getAttribute && btn.getAttribute('aria-pressed')) || '';
                    const al = ((btn.getAttribute && btn.getAttribute('aria-label')) || '').toLowerCase();
                    const svg = likeEl.querySelector ? (likeEl.tagName === 'SVG' ? likeEl : likeEl.querySelector('svg')) : null;
                    const fill = svg ? (svg.getAttribute('fill') || getComputedStyle(svg).fill || '').toLowerCase() : '';
                    alreadyLiked = ap === 'true' || al.includes('unlike') || al.includes('bỏ thích') || fill.includes('254, 44, 85') || fill === '#fe2c55';
                }
                const targetNode = activeArt || host;
                targetNode.setAttribute('data-hb-warmup-idx', '0');
                return [{
                    idx: 0,
                    url: vSrc || window.location.href,
                    author: author.slice(0, 80),
                    text: txt.slice(0, 600),
                    is_video: Boolean(videoEl),
                    video_duration_sec: dur,
                    is_sponsored: chromeText.toLowerCase().includes('sponsored') || chromeText.toLowerCase().includes('được tài trợ') || chromeText.toLowerCase().includes('promotional content'),
                    already_liked: alreadyLiked,
                }];
            }"""
        )

        results: List[Tuple[FeedItem, Any]] = []
        for row in rows or []:
            txt = str(row.get("text") or "")
            author = str(row.get("author") or "")
            url = str(row.get("url") or "")
            vid_id = ""
            if "/video/" in url:
                vid_id = url.split("/video/")[-1].split("?")[0].strip("/")
            item = FeedItem(
                item_id=canonical_feed_item_id("tiktok", vid_id, author, txt),
                platform="tiktok",
                author=author,
                text=txt,
                hashtags=extract_hashtags(txt),
                is_video=bool(row.get("is_video", True)),
                video_duration_sec=float(row.get("video_duration_sec") or 0.0),
                is_sponsored=bool(row.get("is_sponsored", False)),
                already_liked=bool(row.get("already_liked", False)),
                url=url,
            )
            loc = page.locator(f'[data-hb-warmup-idx="{int(row["idx"])}"]').first
            results.append((item, loc))
        return results

    async def like_item(self, ctrl: HumanController, item: FeedItem, handle: Any) -> bool:
        if item.already_liked or handle is None:
            return False
        page = ctrl.page
        assert page is not None
        if "/search" in (page.url or "") and item.url and "/video/" in item.url:
            try:
                desc = handle.locator('[data-e2e="search-card-desc"]').first
                target = desc if await desc.count() > 0 else handle
                await ctrl.human_click(target, timeout=4500, description="open TikTok video to like")
                await asyncio.sleep(2.4)
            except Exception:
                return False

        btn = handle.locator(
            '[data-e2e="like-icon"], [data-e2e="browse-like-icon"], '
            'button[aria-label*="Like" i], button[aria-label*="Thích" i]'
        ).first
        if await btn.count() == 0:
            btn = page.locator('[data-e2e="browse-like-icon"], [data-e2e="like-icon"]').first
        if await btn.count() == 0:
            btn = await ctrl.smart_locate(
                "tiktok_warmup_like",
                ['[data-e2e="like-icon"]', '[data-e2e="browse-like-icon"]', 'button[aria-label*="Like" i]'],
                "TikTok video like heart button",
                timeout=4500,
            )
        if await is_like_active(btn):
            return False
        await ctrl.human_click(btn, timeout=5000, description="TikTok Like")
        await ctrl.pause(0.4, 0.9)
        return True

    async def advance_feed(self, ctrl: HumanController, behavior: HumanBehavior, mode: str) -> None:
        page = ctrl.page
        if page is None:
            return
        if "/search" in (page.url or "") and mode == "search_seed":
            await behavior.scroll_feed(random.uniform(420.0, 640.0))
            await asyncio.sleep(random.uniform(0.9, 1.5))
            return

        # Position pointer inside #column-list-container so wheel/ArrowDown targets the FYP snap scroller.
        try:
            box = await page.evaluate(
                """() => {
                    const sc = document.getElementById('column-list-container') ||
                        document.querySelector('[data-e2e="recommend-list-item-container"]');
                    if (!sc) return null;
                    const r = sc.getBoundingClientRect();
                    return { x: r.left + r.width * 0.5, y: r.top + r.height * 0.5, h: r.height, top: sc.scrollTop };
                }"""
            )
        except Exception:
            box = None

        if isinstance(box, dict) and ctrl.motion and not ctrl._is_mobile:
            try:
                await ctrl._ensure_pointer()
                await ctrl.motion.glide_to(float(box["x"]), float(box["y"]), target_width=140.0)
                await ctrl.motion.wheel(max(420.0, float(box.get("h") or 500) * 0.95))
            except Exception:
                pass
            await asyncio.sleep(random.uniform(1.0, 1.6))
            # If CSS snap ignored wheel, nudge scroller/ArrowDown cleanly.
            try:
                moved = await page.evaluate(
                    """(prevTop) => {
                        const sc = document.getElementById('column-list-container');
                        if (!sc) return true;
                        if (Math.abs(sc.scrollTop - prevTop) > 30) return true;
                        sc.scrollBy({ top: Math.max(420, sc.clientHeight), behavior: 'smooth' });
                        return false;
                    }""",
                    float(box.get("top") or 0.0),
                )
                if not moved:
                    await asyncio.sleep(random.uniform(0.9, 1.5))
            except Exception:
                pass
        else:
            await behavior.scroll_feed(random.uniform(520.0, 780.0))
            await asyncio.sleep(random.uniform(0.9, 1.6))
