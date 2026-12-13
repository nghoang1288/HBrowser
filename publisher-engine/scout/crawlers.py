"""Multi-platform crawlers for AI Niche Scout (YouTube, TikTok, Douyin, Facebook, Bilibili, Xiaohongshu)."""
from __future__ import annotations

import asyncio
import contextvars
from html import unescape
import json
import re
import time
from typing import Any, Callable
from urllib.parse import quote, quote_plus, urlparse

import httpx
from patchright.async_api import async_playwright
import yt_dlp

from core.human_controller import HumanController, emit_event
from .models import (
    CDP_REQUIRED_PLATFORMS,
    ScoutCampaign,
    ScoutCandidate,
    canonical_id,
    detect_scout_platform,
    parse_compact_count,
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_DOUYIN_VID_RE = re.compile(r"/video/(\d{8,25})")
_TIKTOK_VID_RE = re.compile(r"/@[^/]+/video/(\d{8,25})")
_FB_REEL_RE = re.compile(r"/(?:reel|videos)/(\d{6,25})")
_XHS_NOTE_RE = re.compile(r"/(?:explore|item)/([0-9a-fA-F]{16,32})")
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
)


_CURRENT_CAMPAIGN_ID: contextvars.ContextVar[str] = contextvars.ContextVar("scout_campaign_id", default="")
_CURRENT_STEP_PREFIX: contextvars.ContextVar[str] = contextvars.ContextVar("scout_step_prefix", default="[Bước 2/4]")
_PENDING_INITIAL_MINIMIZE: contextvars.ContextVar[list[bool] | None] = contextvars.ContextVar(
    "scout_pending_initial_minimize",
    default=None,
)
_PROGRESS_STATE: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar(
    "scout_progress_state",
    default=None,
)
_CDP_TAB_SEM: contextvars.ContextVar[asyncio.Semaphore | None] = contextvars.ContextVar(
    "scout_cdp_tab_sem",
    default=None,
)
_CDP_OPEN_LOCK: contextvars.ContextVar[asyncio.Lock | None] = contextvars.ContextVar(
    "scout_cdp_open_lock",
    default=None,
)
_CDP_CAPTCHA_LOCK: contextvars.ContextVar[asyncio.Lock | None] = contextvars.ContextVar(
    "scout_cdp_captcha_lock",
    default=None,
)


def _log(platform: str, message: str) -> None:
    emit_event("scout_log", platform=platform, campaign_id=_CURRENT_CAMPAIGN_ID.get(), message=message)


def _advance_progress(platform: str, detail: str) -> None:
    st = _PROGRESS_STATE.get()
    if st and st[1] > 0:
        st[0] = min(st[1], st[0] + 1)
        _log(platform, f"[Bước 2/4 · {st[0]}/{st[1]}] {detail}")
    else:
        _log(platform, f"{_CURRENT_STEP_PREFIX.get()} {detail}")


async def get_cdp_window_info(context: Any, page: Any) -> tuple[int | None, str]:
    """Return (windowId, windowState) for the Chromium window owning `page`."""
    cdp = None
    try:
        cdp = await context.new_cdp_session(page)
        info = await cdp.send("Browser.getWindowForTarget", {})
        win_id = info.get("windowId") if isinstance(info, dict) else None
        bounds = info.get("bounds") if isinstance(info, dict) else {}
        state = str((bounds or {}).get("windowState") or "normal").lower()
        return (int(win_id) if win_id is not None else None), state
    except Exception:
        return None, "normal"
    finally:
        if cdp is not None:
            try:
                await cdp.detach()
            except Exception:
                pass


async def set_cdp_window_state(context: Any, page: Any, state: str = "minimized") -> bool:
    """Set Chromium OS window state ('minimized' | 'normal') via CDP."""
    norm_state = "minimized" if str(state).lower() == "minimized" else "normal"
    cdp = None
    ok = False
    try:
        cdp = await context.new_cdp_session(page)
        info = await cdp.send("Browser.getWindowForTarget", {})
        win_id = info.get("windowId") if isinstance(info, dict) else None
        if win_id is not None:
            await cdp.send(
                "Browser.setWindowBounds",
                {"windowId": int(win_id), "bounds": {"windowState": norm_state}},
            )
            if norm_state == "normal":
                bounds = info.get("bounds") if isinstance(info, dict) else {}
                try:
                    cur = await cdp.send("Browser.getWindowBounds", {"windowId": int(win_id)})
                    if isinstance(cur, dict) and isinstance(cur.get("bounds"), dict):
                        bounds = cur["bounds"]
                except Exception:
                    pass
                left = int((bounds or {}).get("left", 0) or 0)
                top = int((bounds or {}).get("top", 0) or 0)
                width = int((bounds or {}).get("width", 1280) or 1280)
                height = int((bounds or {}).get("height", 840) or 840)
                if left < -500 or top < -500 or width < 600 or height < 450:
                    await cdp.send(
                        "Browser.setWindowBounds",
                        {
                            "windowId": int(win_id),
                            "bounds": {
                                "left": 80,
                                "top": 60,
                                "width": 1280,
                                "height": 840,
                                "windowState": "normal",
                            },
                        },
                    )
            ok = True
    except Exception:
        ok = False
    finally:
        if cdp is not None:
            try:
                await cdp.detach()
            except Exception:
                pass

    if norm_state == "normal":
        try:
            await asyncio.sleep(0.12)
            await page.bring_to_front()
            ok = True
        except Exception:
            pass
    return ok


async def _detect_captcha_on_page(page: Any) -> bool:
    """Detect visible CAPTCHA / slider / checkpoint overlays without trying to bypass them."""
    try:
        url = (page.url or "").lower()
        if any(p in url for p in ("/checkpoint", "/challenge", "/verify", "captcha")):
            return True
        return bool(
            await page.evaluate(
                """() => {
                    const sels = [
                        '.secsdk-captcha-wrapper',
                        '#captcha-verify-image',
                        '.captcha_verify_container',
                        '#captcha_container',
                        '[id*="captcha" i]',
                        '[class*="captcha" i]',
                        'iframe[src*="captcha" i]',
                        'iframe[title*="recaptcha" i]',
                        '[class*="secsdk" i]',
                        '#nc_1_n1z'
                    ];
                    for (const sel of sels) {
                        const els = document.querySelectorAll(sel);
                        for (const el of els) {
                            const st = window.getComputedStyle(el);
                            if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) {
                                continue;
                            }
                            const rect = el.getBoundingClientRect();
                            if (rect.width > 40 && rect.height > 40) {
                                return true;
                            }
                        }
                    }
                    const txt = (document.body?.innerText || '').toLowerCase();
                    const phrases = [
                        '请完成下列验证',
                        '拖动滑块',
                        '拼图验证',
                        '安全验证',
                        'verify to continue',
                        'drag the slider',
                        'fit the puzzle',
                        'select 2 objects',
                        'confirm you are human',
                        'verify your identity',
                        'xác nhận bạn là người thật',
                        'kéo thanh trượt',
                        'kiểm tra bảo mật'
                    ];
                    return phrases.some(p => txt.includes(p));
                }"""
            )
        )
    except Exception:
        return False


async def _wait_for_human_captcha_if_needed(
    context: Any,
    page: Any,
    platform: str,
    timeout_secs: int = 120,
) -> str:
    """If a CAPTCHA appears, pop up the window, notify the user, and pause up to 120s until solved."""
    if not await _detect_captcha_on_page(page):
        return "none"

    lock = _CDP_CAPTCHA_LOCK.get()
    if lock is None:
        return await _handle_captcha_locked(context, page, platform, timeout_secs)
    async with lock:
        if not await _detect_captcha_on_page(page):
            return "none"
        return await _handle_captcha_locked(context, page, platform, timeout_secs)


async def _handle_captcha_locked(
    context: Any,
    page: Any,
    platform: str,
    timeout_secs: int,
) -> str:
    _, prev_state = await get_cdp_window_info(context, page)
    await set_cdp_window_state(context, page, "normal")
    camp_id = _CURRENT_CAMPAIGN_ID.get()
    emit_event(
        "scout_captcha",
        platform=platform,
        campaign_id=camp_id,
        message=(
            f"⚠️ {platform.upper()} yêu cầu giải CAPTCHA / xác minh! "
            f"Cửa sổ trình duyệt đã được bật lên — anh kéo giải giúp em (chờ tối đa {timeout_secs}s), "
            f"xong hệ thống sẽ tự động thu nhỏ và quét tiếp..."
        ),
    )

    poll_interval = 1.5
    max_ticks = max(1, int(timeout_secs / poll_interval))
    for tick in range(1, max_ticks + 1):
        await asyncio.sleep(poll_interval)
        if page.is_closed():
            return "timeout"
        if not await _detect_captcha_on_page(page):
            _log(platform, f"✅ Đã giải xong CAPTCHA trên {platform.upper()} — tiếp tục thu thập video...")
            if prev_state == "minimized":
                await set_cdp_window_state(context, page, "minimized")
            await asyncio.sleep(2.5)
            return "solved"
        if tick % 15 == 0:
            rem = max(0, int((max_ticks - tick) * poll_interval))
            _log(platform, f"⏳ Đang chờ anh giải CAPTCHA trên {platform.upper()}... (còn ~{rem}s)")

    _log(platform, f"⚠️ Hết thời gian chờ giải CAPTCHA ({timeout_secs}s) trên {platform.upper()} — bỏ qua lượt này.")
    return "timeout"


def _clean_text(raw: Any) -> str:
    txt = unescape(str(raw or ""))
    return re.sub(r"\s+", " ", _HTML_TAG_RE.sub("", txt)).strip()


def _parse_mmss_duration(raw: Any) -> float:
    if isinstance(raw, (int, float)):
        return max(0.0, float(raw))
    txt = str(raw or "").strip()
    if not txt:
        return 0.0
    if txt.isdigit():
        return float(txt)
    parts = [p for p in txt.split(":") if p.isdigit()]
    if len(parts) == 2:
        return float(int(parts[0]) * 60 + int(parts[1]))
    if len(parts) == 3:
        return float(int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2]))
    return 0.0


def _ytdlp_extract(url: str, *, flat: bool = False, playlist_end: int | None = None) -> dict[str, Any] | None:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "ignoreerrors": True,
        "socket_timeout": 8,
    }
    if flat:
        opts["extract_flat"] = "in_playlist"
    if playlist_end:
        opts["playlistend"] = int(playlist_end)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            return info if isinstance(info, dict) else None
    except Exception:
        return None


def _iter_dicts(node: Any) -> list[dict[str, Any]]:
    """Breadth-first collection of dict nodes inside nested JSON responses."""
    out: list[dict[str, Any]] = []
    stack: list[Any] = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            out.append(cur)
            for v in cur.values():
                if isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(cur, list):
            for item in cur:
                if isinstance(item, (dict, list)):
                    stack.append(item)
    return out


async def _human_scroll(page: Any, ctrl: HumanController, rounds: int = 3, delay: float = 1.5) -> None:
    for _ in range(rounds):
        try:
            if ctrl.motion and not ctrl._is_mobile:
                await ctrl.motion.wheel(680.0)
            elif ctrl.motion and ctrl._is_mobile:
                await ctrl.motion.touch_swipe(220, 620, 220, 180, flick=True)
            else:
                await page.mouse.wheel(0, 680)
        except Exception:
            try:
                await page.evaluate("() => window.scrollBy(0, 720)")
            except Exception:
                pass
        await asyncio.sleep(delay)


async def _open_background_page(context: Any) -> Any:
    """Create a tab via CDP Target.createTarget(background=True) so minimized windows stay minimized."""
    lock = _CDP_OPEN_LOCK.get()

    async def _create() -> Any:
        existing = [p for p in (getattr(context, "pages", None) or []) if not p.is_closed()]
        if existing:
            cdp = None
            try:
                before = set(existing)
                cdp = await context.new_cdp_session(existing[0])
                await cdp.send("Target.createTarget", {"url": "about:blank", "background": True})
                for _ in range(25):
                    diff = [p for p in context.pages if p not in before and not p.is_closed()]
                    if diff:
                        return diff[-1]
                    await asyncio.sleep(0.04)
            except Exception:
                pass
            finally:
                if cdp is not None:
                    try:
                        await cdp.detach()
                    except Exception:
                        pass
        page = await context.new_page()
        flag = _PENDING_INITIAL_MINIMIZE.get()
        if flag and flag[0]:
            flag[0] = False
            await set_cdp_window_state(context, page, "minimized")
        return page

    if lock is not None:
        async with lock:
            return await _create()
    return await _create()


async def _run_cdp_browse(
    context: Any,
    *,
    platform: str,
    url: str,
    xhr_patterns: tuple[str, ...],
    on_json: Callable[[dict[str, Any]], None] | None = None,
    dom_fallback: Callable[[Any], Any] | None = None,
    scroll_rounds: int = 3,
    count_fn: Callable[[], int] | None = None,
    target_count: int = 0,
    scroll_container_selector: str = "",
) -> None:
    """Open a background tab on the HBrowser CDP context, capture matching XHR JSON, scroll, and clean up."""
    page = await _open_background_page(context)
    ctrl = HumanController(platform)
    pending_tasks: list[asyncio.Task[Any]] = []

    async def _handle_resp(resp: Any) -> None:
        if not on_json or not xhr_patterns:
            return
        rurl = str(getattr(resp, "url", "") or "")
        if not any(pat in rurl for pat in xhr_patterns):
            return
        try:
            if getattr(resp, "status", 0) != 200:
                return
            data = await resp.json()
            if isinstance(data, dict):
                on_json(data)
        except Exception:
            pass

    def _on_response(resp: Any) -> None:
        if on_json and xhr_patterns:
            rurl = str(getattr(resp, "url", "") or "")
            if any(pat in rurl for pat in xhr_patterns):
                pending_tasks.append(asyncio.create_task(_handle_resp(resp)))

    if on_json and xhr_patterns:
        page.on("response", _on_response)

    try:
        pending_min = _PENDING_INITIAL_MINIMIZE.get()
        if pending_min and pending_min[0]:
            pending_min[0] = False
            await set_cdp_window_state(context, page, "minimized")
        await ctrl.attach(page)
        await page.goto(url, wait_until="domcontentloaded", timeout=25000)

        if count_fn is not None:
            for _ in range(8):
                await asyncio.sleep(0.4)
                if pending_tasks:
                    batch = list(pending_tasks)
                    pending_tasks.clear()
                    await asyncio.gather(*batch, return_exceptions=True)
                if count_fn() > 0:
                    break
        else:
            await asyncio.sleep(2.0)

        captcha_status = await _wait_for_human_captcha_if_needed(context, page, platform)
        if captcha_status == "timeout":
            return

        if platform == "douyin":
            try:
                await page.evaluate(
                    """() => {
                        const sels = ['.dy-account-close', '[class*="login"] [class*="close"]', '#login-pannel [class*="close"]'];
                        for (const s of sels) {
                            const el = document.querySelector(s);
                            if (el && typeof el.click === 'function') {
                                el.click();
                                break;
                            }
                        }
                    }"""
                )
            except Exception:
                pass

        empty_rounds = 0
        for _ in range(scroll_rounds):
            prev_cnt = count_fn() if count_fn is not None else -1
            if target_count > 0 and prev_cnt >= target_count:
                break
            if scroll_container_selector:
                try:
                    await page.evaluate(
                        """(sel) => {
                            const list = Array.from(document.querySelectorAll(sel));
                            for (const el of list) {
                                el.scrollTop = el.scrollHeight;
                                el.dispatchEvent(new Event('scroll'));
                            }
                        }""",
                        scroll_container_selector,
                    )
                except Exception:
                    pass
            await _human_scroll(page, ctrl, rounds=1, delay=1.4)
            if await _wait_for_human_captcha_if_needed(context, page, platform) == "timeout":
                return
            if pending_tasks:
                batch = list(pending_tasks)
                pending_tasks.clear()
                await asyncio.gather(*batch, return_exceptions=True)
            if count_fn is not None:
                cur_cnt = count_fn()
                if cur_cnt <= prev_cnt:
                    empty_rounds += 1
                    if empty_rounds >= 2:
                        break
                else:
                    empty_rounds = 0

        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)
        if dom_fallback is not None:
            await dom_fallback(page)
    finally:
        await ctrl.close()
        try:
            if not page.is_closed():
                await page.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# YouTube & YouTube Shorts
# ---------------------------------------------------------------------------


def _normalize_yt_channel_url(url: str) -> str:
    """Append /videos to bare YouTube channel URLs so yt-dlp does not paginate thousands of nested tab items."""
    raw = str(url or "").strip()
    if not raw:
        return raw
    try:
        parsed = urlparse(raw)
        host = (parsed.netloc or "").lower()
        if "youtube.com" not in host and "youtu.be" not in host:
            return raw
        path = (parsed.path or "").rstrip("/")
        if re.match(r"^/(?:@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)$", path):
            return parsed._replace(path=f"{path}/videos").geturl()
    except Exception:
        pass
    return raw


def _yt_channel_targets(url: str) -> list[str]:
    """Expand bare YouTube channel URLs into both /shorts and /videos tabs (prioritizing Shorts)."""
    raw = str(url or "").strip()
    if not raw:
        return []
    try:
        parsed = urlparse(raw)
        host = (parsed.netloc or "").lower()
        if "youtube.com" in host or "youtu.be" in host:
            path = (parsed.path or "").rstrip("/")
            if re.match(r"^/(?:@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)$", path):
                return [
                    parsed._replace(path=f"{path}/shorts").geturl(),
                    parsed._replace(path=f"{path}/videos").geturl(),
                ]
    except Exception:
        pass
    return [_normalize_yt_channel_url(raw)]


def _yt_entry_to_candidate(
    entry: dict[str, Any],
    now: float,
    max_age_hours: float,
    max_duration_sec: float = 600.0,
) -> ScoutCandidate | None:
    if entry.get("is_live") or entry.get("live_status") in ("is_live", "is_upcoming"):
        return None
    vid = str(entry.get("id") or "").strip()
    url = str(entry.get("webpage_url") or entry.get("url") or "").strip()
    if not url:
        return None
    if not url.startswith("http"):
        url = f"https://www.youtube.com/watch?v={url}"
    dur_sec = float(entry.get("duration") or 0.0)
    if max_duration_sec > 0 and dur_sec > max_duration_sec:
        return None
    ts = float(entry.get("timestamp") or entry.get("release_timestamp") or 0.0)
    age_hours = max(0.25, (now - ts) / 3600.0) if ts > 0 else 24.0
    if ts > 0 and age_hours > max_age_hours * 1.5:
        return None

    thumbs = entry.get("thumbnails")
    thumb = str(entry.get("thumbnail") or "").strip()
    if not thumb and isinstance(thumbs, list) and thumbs:
        last_t = thumbs[-1]
        if isinstance(last_t, dict):
            thumb = str(last_t.get("url") or "").strip()

    return ScoutCandidate(
        id=canonical_id("youtube", url, vid),
        platform="youtube",
        url=url,
        title=str(entry.get("title") or "").strip() or url,
        author=str(entry.get("channel") or entry.get("uploader") or "").strip(),
        author_url=str(entry.get("channel_url") or entry.get("uploader_url") or "").strip(),
        thumbnail_url=thumb,
        views=int(entry.get("view_count") or 0),
        likes=int(entry.get("like_count") or 0),
        comments=int(entry.get("comment_count") or 0),
        duration_sec=dur_sec,
        published_at=ts,
        age_hours=round(age_hours, 2),
        has_heatmap=bool(entry.get("heatmap")),
    )


async def crawl_youtube(campaign: ScoutCampaign, _context: Any = None) -> list[ScoutCandidate]:
    ch_urls = [u for u in campaign.channel_urls if detect_scout_platform(u) == "youtube"]
    if not campaign.keywords and not ch_urls:
        return []

    max_dur = float(getattr(campaign, "max_duration_sec", 600.0) or 600.0)
    # Use YouTube's official "Under 4 minutes" search filter (sp=EgIYAQ%253D%253D) for short-form hits,
    # falling back to unfiltered recent search only if 0 short candidates come back.
    kw_specs: list[tuple[str, str | None]] = [
        (
            f"https://www.youtube.com/results?search_query={quote_plus(kw)}&sp=EgIYAQ%253D%253D",
            f"https://www.youtube.com/results?search_query={quote_plus(kw + ' #shorts')}&sp=CAI%253D",
        )
        for kw in campaign.keywords
    ]
    ch_targets: list[tuple[str, str | None]] = []
    for ch in ch_urls:
        for u in _yt_channel_targets(ch):
            ch_targets.append((u, None))
    queries = kw_specs + ch_targets
    fetch_limit = max(int(campaign.per_source_limit or 12) * 2, 20)

    _log(
        "youtube",
        f"Đang quét song song {len(queries)} nguồn YouTube Shorts & video ngắn (<={int(max_dur)}s)...",
    )
    sem = asyncio.Semaphore(6)
    found: dict[str, ScoutCandidate] = {}
    now = time.time()

    async def _fetch_one(idx: int, qurl: str, fb_url: str | None) -> None:
        async with sem:
            added = 0
            flat = await asyncio.to_thread(
                _ytdlp_extract,
                qurl,
                flat=True,
                playlist_end=fetch_limit,
            )
            for entry in (flat or {}).get("entries") or []:
                if not isinstance(entry, dict):
                    continue
                cand = _yt_entry_to_candidate(entry, now, campaign.max_age_hours, max_duration_sec=max_dur)
                if cand and cand.id not in found:
                    found[cand.id] = cand
                    added += 1
            if added == 0 and fb_url:
                flat_fb = await asyncio.to_thread(
                    _ytdlp_extract,
                    fb_url,
                    flat=True,
                    playlist_end=fetch_limit,
                )
                for entry in (flat_fb or {}).get("entries") or []:
                    if not isinstance(entry, dict):
                        continue
                    cand = _yt_entry_to_candidate(entry, now, campaign.max_age_hours, max_duration_sec=max_dur)
                    if cand and cand.id not in found:
                        found[cand.id] = cand
            _advance_progress("youtube", f"Xong YouTube ({idx}/{len(queries)})")

    await asyncio.gather(*[_fetch_one(i, u, fb) for i, (u, fb) in enumerate(queries, 1)], return_exceptions=True)
    items = list(found.values())
    _log("youtube", f"Thu thập được {len(items)} video ngắn YouTube (<={int(max_dur)}s).")
    return items


# ---------------------------------------------------------------------------
# Douyin
# ---------------------------------------------------------------------------


def _extract_douyin_from_payload(payload: dict[str, Any], out: dict[str, ScoutCandidate]) -> None:
    now = time.time()
    for node in _iter_dicts(payload):
        aid = str(node.get("aweme_id") or "").strip()
        stats = node.get("statistics")
        video_obj = node.get("video")
        if not aid or not isinstance(stats, dict) or not isinstance(video_obj, dict):
            continue
        author = node.get("author") or {}
        sec_uid = str(author.get("sec_uid") or "").strip()
        ts = float(node.get("create_time") or 0.0)
        age = max(0.25, (now - ts) / 3600.0) if ts > 0 else 24.0

        play_urls: list[str] = []
        pa = (video_obj.get("play_addr") or {}).get("url_list") or []
        for u in pa:
            s = str(u or "").strip()
            if s.startswith("http"):
                play_urls.append(s.replace("/playwm/", "/play/"))
        cover_list = (video_obj.get("cover") or {}).get("url_list") or []
        thumb = str(cover_list[0]).strip() if cover_list else ""
        dur_raw = float(video_obj.get("duration") or 0.0)
        dur_sec = dur_raw / 1000.0 if dur_raw > 600 else dur_raw

        canon_url = f"https://www.douyin.com/video/{aid}"
        cid = canonical_id("douyin", canon_url, aid)
        out[cid] = ScoutCandidate(
            id=cid,
            platform="douyin",
            url=canon_url,
            download_url=play_urls[0] if play_urls else "",
            title=str(node.get("desc") or "").strip() or f"Douyin #{aid}",
            author=str(author.get("nickname") or "").strip(),
            author_url=f"https://www.douyin.com/user/{sec_uid}" if sec_uid else "",
            thumbnail_url=thumb,
            views=int(stats.get("play_count") or 0),
            likes=int(stats.get("digg_count") or 0),
            comments=int(stats.get("comment_count") or 0),
            shares=int(stats.get("share_count") or 0),
            duration_sec=round(dur_sec, 1),
            published_at=ts,
            age_hours=round(age, 2),
        )


def _normalize_douyin_channel_url(url: str) -> str:
    """Strip single-video query params (?from_tab_name=main&vid=..., modal_id=...) from Douyin user URLs."""
    raw = str(url or "").strip()
    if not raw:
        return raw
    try:
        parsed = urlparse(raw)
        host = (parsed.netloc or "").lower()
        path = parsed.path or ""
        if "douyin.com" in host and path.startswith("/user/"):
            clean_path = path.rstrip("/")
            if clean_path:
                return f"https://www.douyin.com{clean_path}"
    except Exception:
        pass
    return raw


async def crawl_douyin(campaign: ScoutCampaign, context: Any = None) -> list[ScoutCandidate]:
    raw_ch_urls = [u for u in campaign.channel_urls if detect_scout_platform(u) == "douyin"]
    ch_urls = list(
        dict.fromkeys(_normalize_douyin_channel_url(u) for u in raw_ch_urls if _normalize_douyin_channel_url(u))
    )
    if not campaign.keywords and not ch_urls:
        return []
    if context is None:
        _log("douyin", "Bỏ qua Douyin vì chưa có CDP Profile HBrowser.")
        return []

    found: dict[str, ScoutCandidate] = {}
    has_more_seen = [False]
    targets = [f"https://www.douyin.com/search/{quote(kw)}?type=video" for kw in campaign.keywords] + ch_urls
    per_limit = max(1, int(getattr(campaign, "per_source_limit", 12) or 12))
    scroll_rounds = max(2, min(10, (per_limit // 14) + 2))
    _log("douyin", f"Đang quét song song Douyin qua CDP ({len(targets)} nguồn, tối đa {per_limit}/nguồn)...")

    async def _crawl_one(t_idx: int, target_url: str) -> None:
        xhr_hits = [0]

        def _on_json(data: dict[str, Any]) -> None:
            xhr_hits[0] += 1
            if data.get("has_more"):
                has_more_seen[0] = True
            _extract_douyin_from_payload(data, found)

        async def _dom_fb(page: Any) -> None:
            if xhr_hits[0] > 0:
                return
            links = await page.evaluate(
                """() => Array.from(document.querySelectorAll('a[href*="/video/"]')).slice(0, 20).map(a => ({
                    href: a.href || '',
                    text: (a.innerText || a.getAttribute('title') || '').trim()
                }))"""
            )
            for row in links or []:
                href = str(row.get("href") or "")
                m = _DOUYIN_VID_RE.search(href)
                if not m:
                    continue
                aid = m.group(1)
                canon = f"https://www.douyin.com/video/{aid}"
                cid = canonical_id("douyin", canon, aid)
                found.setdefault(
                    cid,
                    ScoutCandidate(
                        id=cid,
                        platform="douyin",
                        url=canon,
                        title=str(row.get("text") or f"Douyin #{aid}")[:120],
                    ),
                )

        sem = _CDP_TAB_SEM.get() or asyncio.Semaphore(3)
        async with sem:
            try:
                await _run_cdp_browse(
                    context,
                    platform="douyin",
                    url=target_url,
                    xhr_patterns=(
                        "/aweme/v1/web/search/item",
                        "/aweme/v1/web/general/search",
                        "/aweme/v1/web/aweme/post",
                    ),
                    on_json=_on_json,
                    dom_fallback=_dom_fb,
                    scroll_rounds=scroll_rounds,
                    count_fn=lambda: len(found),
                    target_count=per_limit if len(targets) == 1 else 0,
                    scroll_container_selector=".route-scroll-container",
                )
            except Exception as exc:
                _log("douyin", f"Lỗi quét {target_url}: {exc}")
            finally:
                _advance_progress("douyin", f"Xong DOUYIN ({t_idx}/{len(targets)})")

    await asyncio.gather(*[_crawl_one(i, u) for i, u in enumerate(targets, 1)], return_exceptions=True)

    ordered = sorted(found.values(), key=lambda c: float(c.published_at or 0.0), reverse=True)
    items = ordered[: per_limit * max(1, len(targets))]
    if len(items) < per_limit and has_more_seen[0]:
        _log(
            "douyin",
            f"Douyin mới trả về {len(items)} video đầu (kênh còn thêm video — đăng nhập tài khoản Douyin trên Profile nếu muốn cuộn lấy toàn bộ kênh).",
        )
    _log("douyin", f"Thu thập được {len(items)} video Douyin.")
    return items


# ---------------------------------------------------------------------------
# TikTok
# ---------------------------------------------------------------------------


def _extract_tiktok_from_payload(payload: dict[str, Any], out: dict[str, ScoutCandidate]) -> None:
    now = time.time()
    for node in _iter_dicts(payload):
        vid = str(node.get("id") or "").strip()
        stats = node.get("stats")
        video_obj = node.get("video")
        if not vid or not isinstance(stats, dict) or not isinstance(video_obj, dict):
            continue
        author = node.get("author") or {}
        uid = str(author.get("uniqueId") or author.get("secUid") or "").strip()
        if not uid:
            continue
        ts = float(node.get("createTime") or 0.0)
        age = max(0.25, (now - ts) / 3600.0) if ts > 0 else 24.0
        canon_url = f"https://www.tiktok.com/@{uid}/video/{vid}"
        cid = canonical_id("tiktok", canon_url, vid)
        out[cid] = ScoutCandidate(
            id=cid,
            platform="tiktok",
            url=canon_url,
            download_url=str(video_obj.get("playAddr") or video_obj.get("downloadAddr") or "").strip(),
            title=str(node.get("desc") or "").strip() or f"TikTok #{vid}",
            author=str(author.get("nickname") or uid).strip(),
            author_url=f"https://www.tiktok.com/@{uid}",
            thumbnail_url=str(video_obj.get("cover") or video_obj.get("originCover") or "").strip(),
            views=int(stats.get("playCount") or 0),
            likes=int(stats.get("diggCount") or 0),
            comments=int(stats.get("commentCount") or 0),
            shares=int(stats.get("shareCount") or 0),
            duration_sec=float(video_obj.get("duration") or 0.0),
            published_at=ts,
            age_hours=round(age, 2),
        )


async def crawl_tiktok(campaign: ScoutCampaign, context: Any = None) -> list[ScoutCandidate]:
    ch_urls = [u for u in campaign.channel_urls if detect_scout_platform(u) == "tiktok"]
    if not campaign.keywords and not ch_urls:
        return []

    found: dict[str, ScoutCandidate] = {}
    if context is not None:
        targets = [f"https://www.tiktok.com/search/video?q={quote_plus(kw)}" for kw in campaign.keywords] + ch_urls
        _log("tiktok", f"Đang quét song song TikTok qua CDP ({len(targets)} nguồn)...")

        async def _crawl_one(t_idx: int, target_url: str) -> None:
            async def _dom_fb(page: Any) -> None:
                rows = await page.evaluate(
                    """() => Array.from(document.querySelectorAll('a[href*="/video/"]')).slice(0, 25).map(a => {
                        const card = a.closest('[data-e2e], div');
                        return {
                            href: a.href || '',
                            text: (a.innerText || a.getAttribute('title') || (card ? card.innerText : '') || '').trim()
                        };
                    })"""
                )
                for row in rows or []:
                    href = str(row.get("href") or "")
                    m = _TIKTOK_VID_RE.search(href)
                    if not m:
                        continue
                    vid = m.group(1)
                    clean_url = href.split("?")[0]
                    cid = canonical_id("tiktok", clean_url, vid)
                    if cid in found:
                        continue
                    txt = _clean_text(row.get("text"))
                    lines = [ln.strip() for ln in str(row.get("text") or "").splitlines() if ln.strip()]
                    views_guess = parse_compact_count(lines[-1]) if lines and re.search(r"[\d.]+[kmbn]?", lines[-1], re.I) else 0
                    found[cid] = ScoutCandidate(
                        id=cid,
                        platform="tiktok",
                        url=clean_url,
                        title=(lines[0] if lines else txt)[:160] or f"TikTok #{vid}",
                        views=views_guess,
                    )

            sem = _CDP_TAB_SEM.get() or asyncio.Semaphore(3)
            async with sem:
                try:
                    await _run_cdp_browse(
                        context,
                        platform="tiktok",
                        url=target_url,
                        xhr_patterns=(
                            "/api/search/item/full",
                            "/api/search/general/full",
                            "/api/post/item_list",
                            "/api/recommend/item_list",
                        ),
                        on_json=lambda data: _extract_tiktok_from_payload(data, found),
                        dom_fallback=_dom_fb,
                        scroll_rounds=2,
                    )
                except Exception as exc:
                    _log("tiktok", f"Lỗi quét {target_url}: {exc}")
                finally:
                    _advance_progress("tiktok", f"Xong TIKTOK ({t_idx}/{len(targets)})")

        await asyncio.gather(*[_crawl_one(i, u) for i, u in enumerate(targets, 1)], return_exceptions=True)
    elif ch_urls:
        _log("tiktok", "Đang quét song song kênh TikTok bằng yt-dlp...")

        async def _crawl_ch(idx: int, ch: str) -> None:
            flat = await asyncio.to_thread(_ytdlp_extract, ch, flat=True, playlist_end=campaign.per_source_limit)
            for entry in (flat or {}).get("entries") or []:
                if not isinstance(entry, dict):
                    continue
                u = str(entry.get("url") or entry.get("webpage_url") or "").strip()
                if not u:
                    continue
                cid = canonical_id("tiktok", u, str(entry.get("id") or ""))
                found[cid] = ScoutCandidate(
                    id=cid,
                    platform="tiktok",
                    url=u,
                    title=str(entry.get("title") or "").strip() or u,
                    author=str(entry.get("uploader") or "").strip(),
                    views=int(entry.get("view_count") or 0),
                    likes=int(entry.get("like_count") or 0),
                    duration_sec=float(entry.get("duration") or 0.0),
                )
            _advance_progress("tiktok", f"Xong kênh TikTok ({idx}/{len(ch_urls)})")

        await asyncio.gather(*[_crawl_ch(i, ch) for i, ch in enumerate(ch_urls, 1)], return_exceptions=True)

    items = list(found.values())[: campaign.per_source_limit * max(1, len(campaign.keywords) + len(ch_urls))]
    _log("tiktok", f"Thu thập được {len(items)} video TikTok.")
    return items


# ---------------------------------------------------------------------------
# Facebook Reels
# ---------------------------------------------------------------------------


async def crawl_facebook(campaign: ScoutCampaign, context: Any = None) -> list[ScoutCandidate]:
    ch_urls = [u for u in campaign.channel_urls if detect_scout_platform(u) == "facebook"]
    if not campaign.keywords and not ch_urls:
        return []
    if context is None:
        _log("facebook", "Bỏ qua Facebook Reels vì chưa có CDP Profile HBrowser.")
        return []

    targets: list[str] = []
    for ch in ch_urls:
        u = ch.rstrip("/")
        if "/reels" not in u and "/watch" not in u and "/reel/" not in u:
            u = f"{u}/reels"
        targets.append(u)
    for kw in campaign.keywords:
        targets.append(f"https://www.facebook.com/watch/search/?q={quote_plus(kw)}")

    found: dict[str, ScoutCandidate] = {}
    _log("facebook", f"Đang quét song song Facebook Reels qua CDP ({len(targets)} nguồn)...")

    async def _crawl_one(t_idx: int, target_url: str) -> None:
        async def _dom_extract(page: Any) -> None:
            rows = await page.evaluate(
                """() => Array.from(document.querySelectorAll('a[href*="/reel/"], a[href*="/videos/"]'))
                    .slice(0, 30)
                    .map(a => {
                        const card = a.closest('[role="article"], div[data-pagelet], div');
                        return {
                            href: a.href || '',
                            aria: a.getAttribute('aria-label') || '',
                            text: (a.innerText || (card ? card.innerText : '') || '').trim()
                        };
                    })"""
            )
            for row in rows or []:
                href = str(row.get("href") or "")
                m = _FB_REEL_RE.search(href)
                if not m:
                    continue
                rid = m.group(1)
                clean_url = f"https://www.facebook.com/reel/{rid}"
                cid = canonical_id("facebook", clean_url, rid)
                if cid in found:
                    continue
                raw_txt = str(row.get("text") or row.get("aria") or "")
                lines = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]
                views = 0
                for ln in lines:
                    if re.search(r"(view|lượt xem|plays?|k|m|tr|n)\b", ln, re.I) and any(ch.isdigit() for ch in ln):
                        cand_v = parse_compact_count(ln)
                        if cand_v > views:
                            views = cand_v
                title = next((ln for ln in lines if len(ln) >= 6), "") or f"Facebook Reel #{rid}"
                found[cid] = ScoutCandidate(
                    id=cid,
                    platform="facebook",
                    url=clean_url,
                    title=title[:160],
                    views=views,
                )

        sem = _CDP_TAB_SEM.get() or asyncio.Semaphore(3)
        async with sem:
            try:
                await _run_cdp_browse(
                    context,
                    platform="facebook",
                    url=target_url,
                    xhr_patterns=(),
                    dom_fallback=_dom_extract,
                    scroll_rounds=2,
                )
            except Exception as exc:
                _log("facebook", f"Lỗi quét {target_url}: {exc}")
            finally:
                _advance_progress("facebook", f"Xong FACEBOOK ({t_idx}/{len(targets)})")

    await asyncio.gather(*[_crawl_one(i, u) for i, u in enumerate(targets, 1)], return_exceptions=True)

    items = list(found.values())[: campaign.per_source_limit * max(1, len(targets))]
    _log("facebook", f"Thu thập được {len(items)} video Facebook Reels.")
    return items


# ---------------------------------------------------------------------------
# Bilibili
# ---------------------------------------------------------------------------


async def crawl_bilibili(campaign: ScoutCampaign, context: Any = None) -> list[ScoutCandidate]:
    ch_urls = [u for u in campaign.channel_urls if detect_scout_platform(u) == "bilibili"]
    if not campaign.keywords and not ch_urls:
        return []

    found: dict[str, ScoutCandidate] = {}
    now = time.time()
    _log("bilibili", f"Đang quét song song Bilibili ({len(campaign.keywords)} từ khóa, {len(ch_urls)} kênh)...")

    if campaign.keywords:
        headers = {
            "User-Agent": _USER_AGENT,
            "Referer": "https://search.bilibili.com/",
        }
        try:
            async with httpx.AsyncClient(headers=headers, timeout=15.0, follow_redirects=True) as client:
                await client.get("https://www.bilibili.com/")

                async def _fetch_bili_kw(idx: int, kw: str) -> None:
                    api_url = (
                        "https://api.bilibili.com/x/web-interface/search/type"
                        f"?search_type=video&keyword={quote(kw)}&order=pubdate&page=1&page_size={campaign.per_source_limit}"
                    )
                    resp = await client.get(api_url)
                    if resp.status_code == 200:
                        data = resp.json()
                        results = ((data.get("data") or {}).get("result")) or []
                        for item in results:
                            if not isinstance(item, dict):
                                continue
                            bvid = str(item.get("bvid") or "").strip()
                            if not bvid:
                                continue
                            canon = f"https://www.bilibili.com/video/{bvid}"
                            cid = canonical_id("bilibili", canon, bvid)
                            ts = float(item.get("pubdate") or 0.0)
                            age = max(0.25, (now - ts) / 3600.0) if ts > 0 else 24.0
                            pic = str(item.get("pic") or "").strip()
                            if pic.startswith("//"):
                                pic = f"https:{pic}"
                            found[cid] = ScoutCandidate(
                                id=cid,
                                platform="bilibili",
                                url=canon,
                                title=_clean_text(item.get("title")),
                                author=str(item.get("author") or "").strip(),
                                author_url=f"https://space.bilibili.com/{item.get('mid')}" if item.get("mid") else "",
                                thumbnail_url=pic,
                                views=parse_compact_count(item.get("play")),
                                likes=parse_compact_count(item.get("like") or item.get("favorites")),
                                comments=parse_compact_count(item.get("review") or item.get("danmaku")),
                                duration_sec=_parse_mmss_duration(item.get("duration")),
                                published_at=ts,
                                age_hours=round(age, 2),
                            )
                    _advance_progress("bilibili", f"Xong Bilibili ({idx}/{len(campaign.keywords)})")

                await asyncio.gather(*[_fetch_bili_kw(i, kw) for i, kw in enumerate(campaign.keywords, 1)], return_exceptions=True)
        except Exception as exc:
            _log("bilibili", f"Bilibili API fallback ({exc})")

    # Fallback via CDP DOM if keywords returned nothing (e.g. WBI rate limit)
    if campaign.keywords and not found and context is not None:
        async def _bili_cdp_one(kw: str) -> None:
            async def _bili_dom(page: Any) -> None:
                rows = await page.evaluate(
                    """() => Array.from(document.querySelectorAll('a[href*="/video/BV"]')).slice(0, 20).map(a => ({
                        href: a.href || '',
                        text: (a.innerText || a.getAttribute('title') || '').trim()
                    }))"""
                )
                for row in rows or []:
                    href = str(row.get("href") or "")
                    m = re.search(r"/(BV[0-9A-Za-z]{8,14})", href)
                    if not m:
                        continue
                    bvid = m.group(1)
                    canon = f"https://www.bilibili.com/video/{bvid}"
                    cid = canonical_id("bilibili", canon, bvid)
                    found.setdefault(
                        cid,
                        ScoutCandidate(
                            id=cid,
                            platform="bilibili",
                            url=canon,
                            title=_clean_text(row.get("text")) or f"Bilibili {bvid}",
                        ),
                    )

            sem = _CDP_TAB_SEM.get() or asyncio.Semaphore(3)
            async with sem:
                try:
                    await _run_cdp_browse(
                        context,
                        platform="bilibili",
                        url=f"https://search.bilibili.com/all?keyword={quote(kw)}&order=pubdate",
                        xhr_patterns=(),
                        dom_fallback=_bili_dom,
                        scroll_rounds=2,
                    )
                except Exception as exc:
                    _log("bilibili", f"Lỗi CDP Bilibili: {exc}")

        await asyncio.gather(*[_bili_cdp_one(kw) for kw in campaign.keywords], return_exceptions=True)

    if ch_urls:
        async def _fetch_bili_ch(idx: int, ch: str) -> None:
            flat = await asyncio.to_thread(_ytdlp_extract, ch, flat=True, playlist_end=campaign.per_source_limit)
            for entry in (flat or {}).get("entries") or []:
                if not isinstance(entry, dict):
                    continue
                u = str(entry.get("url") or entry.get("webpage_url") or "").strip()
                if not u:
                    continue
                cid = canonical_id("bilibili", u, str(entry.get("id") or ""))
                found.setdefault(
                    cid,
                    ScoutCandidate(
                        id=cid,
                        platform="bilibili",
                        url=u,
                        title=str(entry.get("title") or "").strip() or u,
                        author=str(entry.get("uploader") or "").strip(),
                        views=int(entry.get("view_count") or 0),
                        duration_sec=float(entry.get("duration") or 0.0),
                    ),
                )
            _advance_progress("bilibili", f"Xong kênh Bilibili ({idx}/{len(ch_urls)})")

        await asyncio.gather(*[_fetch_bili_ch(i, ch) for i, ch in enumerate(ch_urls, 1)], return_exceptions=True)

    items = list(found.values())
    _log("bilibili", f"Thu thập được {len(items)} video Bilibili.")
    return items


# ---------------------------------------------------------------------------
# Xiaohongshu (Tiểu Hồng Thư)
# ---------------------------------------------------------------------------


def _extract_xhs_from_payload(payload: dict[str, Any], out: dict[str, ScoutCandidate]) -> None:
    for node in _iter_dicts(payload):
        note_card = node.get("note_card")
        note_id = str(node.get("id") or node.get("note_id") or "").strip()
        if not note_id or not isinstance(note_card, dict):
            continue
        if str(note_card.get("type") or "").lower() != "video":
            continue
        xsec = str(node.get("xsec_token") or "").strip()
        user = note_card.get("user") or {}
        interact = note_card.get("interact_info") or {}
        cover = note_card.get("cover") or {}
        canon_url = f"https://www.xiaohongshu.com/explore/{note_id}"
        if xsec:
            canon_url = f"{canon_url}?xsec_token={quote(xsec)}&xsec_source=pc_search"
        cid = canonical_id("xiaohongshu", canon_url, note_id)
        out[cid] = ScoutCandidate(
            id=cid,
            platform="xiaohongshu",
            url=canon_url,
            title=str(note_card.get("display_title") or note_card.get("title") or "").strip() or f"XHS #{note_id}",
            author=str(user.get("nickname") or "").strip(),
            author_url=f"https://www.xiaohongshu.com/user/profile/{user.get('user_id')}" if user.get("user_id") else "",
            thumbnail_url=str(cover.get("url_default") or cover.get("url_pre") or "").strip(),
            likes=parse_compact_count(interact.get("liked_count")),
        )


async def crawl_xiaohongshu(campaign: ScoutCampaign, context: Any = None) -> list[ScoutCandidate]:
    ch_urls = [u for u in campaign.channel_urls if detect_scout_platform(u) == "xiaohongshu"]
    if not campaign.keywords and not ch_urls:
        return []
    if context is None:
        _log("xiaohongshu", "Bỏ qua Tiểu Hồng Thư vì chưa có CDP Profile HBrowser.")
        return []

    found: dict[str, ScoutCandidate] = {}
    targets = [
        f"https://www.xiaohongshu.com/search_result?keyword={quote(kw)}&source=web_search_result_notes"
        for kw in campaign.keywords
    ] + ch_urls
    _log("xiaohongshu", f"Đang quét song song Tiểu Hồng Thư qua CDP ({len(targets)} nguồn)...")

    async def _crawl_one(t_idx: int, target_url: str) -> None:
        xhr_hits = [0]

        def _on_json(data: dict[str, Any]) -> None:
            xhr_hits[0] += 1
            _extract_xhs_from_payload(data, found)

        async def _dom_fb(page: Any) -> None:
            if xhr_hits[0] > 0:
                return
            rows = await page.evaluate(
                """() => Array.from(document.querySelectorAll('a[href*="/explore/"], section.note-item a')).slice(0, 20).map(a => ({
                    href: a.href || '',
                    text: (a.closest('section')?.innerText || a.innerText || '').trim()
                }))"""
            )
            for row in rows or []:
                href = str(row.get("href") or "")
                m = _XHS_NOTE_RE.search(href)
                if not m:
                    continue
                nid = m.group(1)
                cid = canonical_id("xiaohongshu", href, nid)
                lines = [ln.strip() for ln in str(row.get("text") or "").splitlines() if ln.strip()]
                likes = parse_compact_count(lines[-1]) if lines and any(ch.isdigit() for ch in lines[-1]) else 0
                found.setdefault(
                    cid,
                    ScoutCandidate(
                        id=cid,
                        platform="xiaohongshu",
                        url=href,
                        title=(lines[0] if lines else f"XHS #{nid}")[:140],
                        likes=likes,
                    ),
                )

        sem = _CDP_TAB_SEM.get() or asyncio.Semaphore(3)
        async with sem:
            try:
                await _run_cdp_browse(
                    context,
                    platform="xiaohongshu",
                    url=target_url,
                    xhr_patterns=("/api/sns/web/v1/search/notes", "/api/sns/web/v1/user_posted"),
                    on_json=_on_json,
                    dom_fallback=_dom_fb,
                    scroll_rounds=2,
                )
            except Exception as exc:
                _log("xiaohongshu", f"Lỗi quét {target_url}: {exc}")
            finally:
                _advance_progress("xiaohongshu", f"Xong XIAOHONGSHU ({t_idx}/{len(targets)})")

    await asyncio.gather(*[_crawl_one(i, u) for i, u in enumerate(targets, 1)], return_exceptions=True)

    items = list(found.values())[: campaign.per_source_limit * max(1, len(targets))]
    _log("xiaohongshu", f"Thu thập được {len(items)} video Tiểu Hồng Thư.")
    return items


# ---------------------------------------------------------------------------
# Campaign Orchestrator
# ---------------------------------------------------------------------------

_CRAWLERS: dict[str, Callable[[ScoutCampaign, Any], Any]] = {
    "youtube": crawl_youtube,
    "douyin": crawl_douyin,
    "tiktok": crawl_tiktok,
    "facebook": crawl_facebook,
    "bilibili": crawl_bilibili,
    "xiaohongshu": crawl_xiaohongshu,
}


async def crawl_campaign(
    campaign: ScoutCampaign,
    cdp_url: str | None = None,
    minimize_window: bool = True,
) -> list[ScoutCandidate]:
    """Run all configured platform crawlers for a campaign concurrently and return deduplicated candidates."""
    tok = _CURRENT_CAMPAIGN_ID.set(campaign.id)
    tok_min = _PENDING_INITIAL_MINIMIZE.set([bool(minimize_window)])
    tok_sem = _CDP_TAB_SEM.set(asyncio.Semaphore(3))
    tok_open = _CDP_OPEN_LOCK.set(asyncio.Lock())
    tok_cap = _CDP_CAPTCHA_LOCK.set(asyncio.Lock())
    enabled_plats: list[str] = list(dict.fromkeys(campaign.platforms))
    for ch in campaign.channel_urls:
        p = detect_scout_platform(ch)
        if p and p not in enabled_plats:
            enabled_plats.append(p)

    active_plats = [p for p in enabled_plats if p in _CRAWLERS]
    max_dur = float(getattr(campaign, "max_duration_sec", 600.0) or 600.0)
    total_units = 0
    for p in active_plats:
        ch_urls_p = [u for u in campaign.channel_urls if detect_scout_platform(u) == p]
        if p == "youtube":
            yt_ch_units = sum(len(_yt_channel_targets(u)) for u in ch_urls_p)
            total_units += len(campaign.keywords) + yt_ch_units
        elif p in ("tiktok", "bilibili", "douyin", "facebook", "xiaohongshu"):
            total_units += len(campaign.keywords) + len(ch_urls_p)
    tok_prog = _PROGRESS_STATE.set([0, max(1, total_units)])
    try:
        needs_cdp = any(p in CDP_REQUIRED_PLATFORMS for p in active_plats)
        collected: dict[str, ScoutCandidate] = {}

        async def _run_plat(plat: str, context: Any) -> None:
            fn = _CRAWLERS[plat]
            try:
                items = await fn(campaign, context)
            except Exception as exc:
                _log(plat, f"Lỗi không mong muốn khi quét {plat}: {exc}")
                items = []
            for cand in items:
                if max_dur > 0 and cand.duration_sec > max_dur:
                    continue
                cand.campaign_id = campaign.id
                cand.niche_id = campaign.niche_preset_id
                collected.setdefault(cand.id, cand)

        async def _run_all(context: Any) -> None:
            if not active_plats:
                return
            _log(
                "scout",
                f"[Bước 2/4 · 0/{max(1, total_units)}] Quét song song {len(active_plats)} trang ({max(1, total_units)} nguồn)...",
            )
            await asyncio.gather(*[_run_plat(plat, context) for plat in active_plats], return_exceptions=True)

        if cdp_url and needs_cdp:
            async with async_playwright() as pw:
                browser = await pw.chromium.connect_over_cdp(cdp_url)
                context = browser.contexts[0] if browser.contexts else await browser.new_context()
                if minimize_window:
                    pages = [p for p in context.pages if not p.is_closed()]
                    if pages:
                        if await set_cdp_window_state(context, pages[0], "minimized"):
                            flag = _PENDING_INITIAL_MINIMIZE.get()
                            if flag:
                                flag[0] = False
                await _run_all(context)
        else:
            await _run_all(None)

        return list(collected.values())
    finally:
        _PROGRESS_STATE.reset(tok_prog)
        _CDP_CAPTCHA_LOCK.reset(tok_cap)
        _CDP_OPEN_LOCK.reset(tok_open)
        _CDP_TAB_SEM.reset(tok_sem)
        _PENDING_INITIAL_MINIMIZE.reset(tok_min)
        _CURRENT_CAMPAIGN_ID.reset(tok)
