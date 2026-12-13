"""Async Playwright CDP scraper and merger for social channel metrics in HBrowser Hồ sơ Kênh."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional, Tuple


def parse_compact_number(raw: str | None) -> Optional[int]:
    """Parse English/Vietnamese compact numbers like '1.2K', '3,5 Tr', '12 nghìn', '1,234'."""
    if not raw:
        return None
    s = str(raw).strip().replace("\xa0", " ").lower()
    if not s:
        return None
    mult = 1.0
    m_suffix = re.search(r"([kmbt]|triệu|tr|nghìn|ngàn|n|tỷ)\s*$", s)
    if m_suffix:
        suf = m_suffix.group(1)
        s = s[: m_suffix.start()].strip()
        if suf in ("k", "n", "nghìn", "ngàn"):
            mult = 1_000.0
        elif suf in ("m", "tr", "triệu"):
            mult = 1_000_000.0
        elif suf in ("b", "tỷ"):
            mult = 1_000_000_000.0
        elif suf == "t":
            mult = 1_000_000_000_000.0

    num_part = re.sub(r"[^0-9.,]", "", s)
    if not num_part:
        return None
    if mult > 1.0:
        if "," in num_part and "." in num_part:
            num_part = num_part.replace(",", "")
        elif "," in num_part:
            num_part = num_part.replace(",", ".")
        try:
            return int(round(float(num_part) * mult))
        except ValueError:
            return None

    digits = re.sub(r"[.,]", "", num_part)
    if not digits.isdigit():
        return None
    return int(digits)


def _normalize_url(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if s.startswith("http://") or s.startswith("https://"):
        return s
    return f"https://{s}"


async def _body_text(page: Any, limit: int = 4000) -> str:
    try:
        body = page.locator("body")
        if await body.count() > 0:
            txt = await body.inner_text(timeout=3000)
            return str(txt or "")[:limit]
    except Exception:
        pass
    return ""


async def _inspect_youtube(page: Any, ch: Dict[str, Any], *, quick: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {"status": "ok"}
    url = _normalize_url(str(ch.get("url") or ""))
    ext_id = str(ch.get("external_id") or "").strip()
    handle = str(ch.get("handle") or "").strip()
    if not url and ext_id:
        url = f"https://www.youtube.com/channel/{ext_id}"
    elif not url and handle:
        h = handle if handle.startswith("@") else f"@{handle}"
        url = f"https://www.youtube.com/{h}"
    if not url and not ext_id:
        return {"status": "error"}

    settle_ms = 2000 if quick else 3200
    had_login = False

    if url:
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            await page.wait_for_timeout(settle_ms)
            if "accounts.google.com" in str(page.url or "").lower():
                had_login = True
            else:
                yt_meta = await page.evaluate(
                    """() => {
                      const canon = document.querySelector('link[rel="canonical"]')?.getAttribute('href') || '';
                      return {
                        canon,
                        text: (document.body?.innerText || '').slice(0, 3500),
                      };
                    }"""
                )
                canon = str((yt_meta or {}).get("canon") or "")
                m_uc = re.search(r"/channel/(UC[A-Za-z0-9_-]{10,})", canon)
                if m_uc and not ext_id:
                    out["external_id"] = m_uc.group(1)
                    ext_id = m_uc.group(1)
                txt = str((yt_meta or {}).get("text") or "")
                m_sub = re.search(
                    r"([0-9][0-9.,]*\s*(?:[KMB]|triệu|tr|nghìn|ngàn|n)?)\s*(?:subscribers|người đăng ký)",
                    txt,
                    re.I,
                )
                if m_sub:
                    v = parse_compact_number(m_sub.group(1))
                    if v is not None:
                        out["followers"] = v
                m_vid = re.search(
                    r"([0-9][0-9.,]*\s*(?:[KMB]|triệu|tr|nghìn|ngàn|n)?)\s*(?:videos|video)\b",
                    txt,
                    re.I,
                )
                if m_vid:
                    v = parse_compact_number(m_vid.group(1))
                    if v is not None:
                        out["posts"] = v

                about_url = url.rstrip("/") + "/about"
                await page.goto(about_url, wait_until="domcontentloaded", timeout=15000)
                await page.wait_for_timeout(1500 if quick else 2200)
                about_data = await page.evaluate(
                    """() => {
                      const raw = JSON.stringify(window.ytInitialData || {});
                      const m = raw.match(/"viewCountText"\\s*:\\s*"([^"]+)"/);
                      const m2 = raw.match(/"channelId"\\s*:\\s*"(UC[A-Za-z0-9_-]{10,})"/);
                      return {
                        viewCountText: m ? m[1] : '',
                        channelId: m2 ? m2[1] : '',
                      };
                    }"""
                )
                if about_data.get("channelId") and not out.get("external_id") and not ch.get("external_id"):
                    out["external_id"] = about_data["channelId"]
                    ext_id = str(about_data["channelId"])
                m_vc = re.search(
                    r"([0-9][0-9.,]*\s*(?:[KMB]|triệu|tr|nghìn|ngàn|n)?)\s*(?:views|lượt xem)",
                    str((about_data or {}).get("viewCountText") or ""),
                    re.I,
                )
                if m_vc:
                    v = parse_compact_number(m_vc.group(1))
                    if v is not None:
                        out["views"] = v
        except Exception:
            if not out.get("followers") and not out.get("views"):
                out["status"] = "error"

    uc_id = str(out.get("external_id") or ext_id or "").strip()
    need_studio = bool(uc_id) and (not quick or "followers" not in out or "views" not in out)
    if need_studio:
        try:
            await page.goto(f"https://studio.youtube.com/channel/{uc_id}", wait_until="domcontentloaded", timeout=20000)
            await page.wait_for_timeout(2500 if quick else 3500)
            if "accounts.google.com" in str(page.url or "").lower():
                if "followers" not in out and "views" not in out:
                    had_login = True
            else:
                st_txt = await _body_text(page, limit=5000)
                m_s = re.search(
                    r"(?:Current subscribers|Số người đăng ký hiện tại)\s*[\r\n]+\s*([0-9][0-9.,]*)",
                    st_txt,
                    re.I,
                )
                if m_s:
                    sv = parse_compact_number(m_s.group(1))
                    if sv is not None:
                        out["followers"] = sv
                m_v = re.search(
                    r"(?:Views|Lượt xem)\s*[\r\n]+\s*([0-9][0-9.,]*\s*(?:[KMB]|triệu|tr|nghìn|ngàn|n)?)",
                    st_txt,
                    re.I,
                )
                if m_v:
                    vv = parse_compact_number(m_v.group(1))
                    if vv is not None and (out.get("views") is None or vv > out["views"]):
                        out["views"] = vv
        except Exception:
            pass

    if had_login and "followers" not in out and "views" not in out:
        out["status"] = "login"
    return out


async def _inspect_tiktok(page: Any, ch: Dict[str, Any], *, quick: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {"status": "ok"}
    url = _normalize_url(str(ch.get("url") or ""))
    handle = str(ch.get("handle") or "").strip()
    if not url and handle:
        h = handle if handle.startswith("@") else f"@{handle}"
        url = f"https://www.tiktok.com/{h}"
    if not url:
        return {"status": "error"}

    settle_ms = 2200 if quick else 3500
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        await page.wait_for_timeout(settle_ms)
        body = await _body_text(page, limit=4000)
        if re.search(r"verify you are human|captcha|slider", body, re.I):
            return {"status": "captcha"}
        flw_el = page.locator("[data-e2e='followers-count']").first
        if await flw_el.count() > 0:
            val = parse_compact_number(await flw_el.inner_text(timeout=2000))
            if val is not None:
                out["followers"] = val
        posts_count = await page.locator("[data-e2e='user-post-item']").count()
        if posts_count > 0:
            out["posts"] = int(posts_count)
    except Exception:
        out["status"] = "error"

    if not quick and out.get("status") != "captcha":
        try:
            await page.goto("https://www.tiktok.com/tiktokstudio/analytics", wait_until="domcontentloaded", timeout=18000)
            await page.wait_for_timeout(3000)
            cur_url = str(page.url or "").lower()
            st_body = await _body_text(page, limit=5000)
            if re.search(r"verify you are human|captcha|slider", st_body, re.I):
                return {"status": "captcha"}
            if "/login" not in cur_url:
                m_vw = re.search(
                    r"(?:Video views|Lượt xem video)\s*[\r\n]+\s*([0-9][0-9.,]*\s*(?:[KMB]|triệu|tr|nghìn|ngàn|n)?)",
                    st_body,
                    re.I,
                )
                if m_vw:
                    vv = parse_compact_number(m_vw.group(1))
                    if vv is not None:
                        out["views"] = vv
                m_cm = re.search(
                    r"(?:Comments|Bình luận)\s*[\r\n]+\s*([0-9][0-9.,]*\s*(?:[KMB]|triệu|tr|nghìn|ngàn|n)?)",
                    st_body,
                    re.I,
                )
                if m_cm:
                    cv = parse_compact_number(m_cm.group(1))
                    if cv is not None:
                        out["comments"] = cv
        except Exception:
            pass
    return out


async def _inspect_instagram(page: Any, ch: Dict[str, Any], *, quick: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {"status": "ok"}
    url = _normalize_url(str(ch.get("url") or ""))
    handle = str(ch.get("handle") or "").strip().lstrip("@")
    if not url and handle:
        url = f"https://www.instagram.com/{handle}/"
    if not url:
        return {"status": "error"}

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        await page.wait_for_timeout(2000 if quick else 3000)
        if "/accounts/login" in str(page.url or "").lower():
            return {"status": "login"}
        meta_desc = await page.evaluate(
            """() => document.querySelector('meta[name="description"]')?.getAttribute('content') || ''"""
        )
        hdr = page.locator("header").first
        hdr_txt = await hdr.inner_text(timeout=3000) if await hdr.count() > 0 else ""
        txt = f"{meta_desc}\n{hdr_txt}"
        m_flw = re.search(
            r"([0-9][0-9.,]*\s*(?:[KMB]|triệu|tr|nghìn|ngàn|n)?)\s*(?:Followers|followers|người theo dõi)",
            txt,
            re.I,
        )
        if m_flw:
            v = parse_compact_number(m_flw.group(1))
            if v is not None:
                out["followers"] = v
        m_posts = re.search(
            r"([0-9][0-9.,]*\s*(?:[KMB]|triệu|tr|nghìn|ngàn|n)?)\s*(?:Posts|posts|bài viết)",
            txt,
            re.I,
        )
        if m_posts:
            v = parse_compact_number(m_posts.group(1))
            if v is not None:
                out["posts"] = v
    except Exception:
        out["status"] = "error"
    return out


async def _inspect_threads(page: Any, ch: Dict[str, Any], *, quick: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {"status": "ok"}
    url = _normalize_url(str(ch.get("url") or ""))
    handle = str(ch.get("handle") or "").strip()
    if not url and handle:
        h = handle if handle.startswith("@") else f"@{handle}"
        url = f"https://www.threads.com/{h}"
    if not url:
        return {"status": "error"}

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        await page.wait_for_timeout(2000 if quick else 3000)
        if "/login" in str(page.url or "").lower():
            return {"status": "login"}
        meta_desc = await page.evaluate(
            """() => document.querySelector('meta[name="description"]')?.getAttribute('content') || ''"""
        )
        body_txt = await _body_text(page, limit=2500)
        txt = f"{meta_desc}\n{body_txt}"
        m_flw = re.search(
            r"([0-9][0-9.,]*\s*(?:[KMB]|triệu|tr|nghìn|ngàn|n)?)\s*(?:followers|người theo dõi)",
            txt,
            re.I,
        )
        if m_flw:
            v = parse_compact_number(m_flw.group(1))
            if v is not None:
                out["followers"] = v
    except Exception:
        out["status"] = "error"
    return out


async def _inspect_facebook(page: Any, ch: Dict[str, Any], *, quick: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {"status": "ok"}
    url = _normalize_url(str(ch.get("url") or ""))
    ext_id = str(ch.get("external_id") or "").strip()
    if not url and ext_id:
        url = f"https://www.facebook.com/{ext_id}"
    if not url:
        return {"status": "error"}

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        await page.wait_for_timeout(2000 if quick else 3000)
        cur_url = str(page.url or "").lower()
        if "/login" in cur_url or "/checkpoint" in cur_url or "two_step" in cur_url:
            return {"status": "login"}
        txt = await _body_text(page, limit=4000)
        m = re.search(
            r"([0-9][0-9.,]*\s*(?:[KMB]|triệu|tr|nghìn|ngàn|n)?)\s*(?:followers|người theo dõi)",
            txt,
            re.I,
        )
        if m:
            val = parse_compact_number(m.group(1))
            if val is not None:
                out["followers"] = val
    except Exception:
        out["status"] = "error"

    if ext_id and not quick and out.get("status") == "ok":
        try:
            await page.goto(
                f"https://business.facebook.com/latest/insights/overview?asset_id={ext_id}",
                wait_until="domcontentloaded",
                timeout=18000,
            )
            await page.wait_for_timeout(3000)
            ins_txt = await _body_text(page, limit=4000)
            m_v = re.search(
                r"(?:Views|Lượt xem|Content views)\s*[\r\n]+\s*([0-9][0-9.,]*\s*(?:[KMB]|triệu|tr|nghìn|ngàn|n)?)",
                ins_txt,
                re.I,
            )
            if m_v:
                vv = parse_compact_number(m_v.group(1))
                if vv is not None:
                    out["views"] = vv
        except Exception:
            pass
    return out


_INSPECTORS = {
    "youtube": _inspect_youtube,
    "tiktok": _inspect_tiktok,
    "instagram": _inspect_instagram,
    "threads": _inspect_threads,
    "facebook": _inspect_facebook,
}


def merge_channel_metrics(
    account_info: Dict[str, Any],
    scraped_by_idx: Dict[int, Dict[str, Any]],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[str]]:
    """Merge scraped channel metrics cleanly while preserving notes, credentials, history & higher lifetime totals."""
    merged = copy.deepcopy(account_info if isinstance(account_info, dict) else {})
    channels = merged.get("channels")
    if not isinstance(channels, list):
        merged["channels"] = []
        return merged, [], []

    reports: List[Dict[str, Any]] = []
    blocked: List[str] = []
    any_ok = False

    for idx, ch in enumerate(channels):
        if not isinstance(ch, dict):
            continue
        plat = str(ch.get("platform") or "").strip().lower()
        upd = scraped_by_idx.get(idx) or {}
        st = str(upd.get("status") or ("skipped" if idx not in scraped_by_idx else "ok"))

        if st in ("captcha", "login"):
            if plat and plat not in blocked:
                blocked.append(plat)

        if st == "ok":
            any_ok = True
            ext_new = str(upd.get("external_id") or "").strip()
            if ext_new and not str(ch.get("external_id") or "").strip():
                ch["external_id"] = ext_new

            for k in ("followers", "views", "comments", "posts"):
                val = upd.get(k)
                if val is None:
                    continue
                cur_val = ch.get(k)
                # Guard against overwriting higher lifetime views with partial 28-day / header views.
                if k == "views" and isinstance(cur_val, (int, float)) and val < cur_val and plat in ("youtube", "facebook", "threads", "tiktok"):
                    continue
                # Guard against overwriting higher TikTok post totals with un-scrolled first-page grid count.
                if k == "posts" and isinstance(cur_val, (int, float)) and plat == "tiktok" and val <= cur_val:
                    continue
                ch[k] = int(val)

        reports.append(
            {
                "platform": plat,
                "name": ch.get("name") or ch.get("handle") or plat,
                "status": st,
                "followers": ch.get("followers"),
                "views": ch.get("views"),
                "comments": ch.get("comments"),
                "posts": ch.get("posts"),
            }
        )

    if any_ok:
        merged["stats_updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    return merged, reports, blocked


async def sync_account_metrics_on_context(
    context: Any,
    account_info: Dict[str, Any],
    *,
    quick: bool = False,
) -> Dict[str, Any]:
    """Open a temporary tab on an existing Playwright BrowserContext and scrape all attached channels."""
    channels = account_info.get("channels") if isinstance(account_info, dict) else None
    if not isinstance(channels, list) or not channels:
        return {
            "ok": True,
            "updated_count": 0,
            "account_info": copy.deepcopy(account_info or {}),
            "channels": [],
            "blocked": [],
        }

    scraped: Dict[int, Dict[str, Any]] = {}
    page = await context.new_page()
    try:
        for idx, ch in enumerate(channels):
            if not isinstance(ch, dict):
                continue
            plat = str(ch.get("platform") or "").strip().lower()
            inspector = _INSPECTORS.get(plat)
            if inspector is None:
                scraped[idx] = {"status": "skipped"}
                continue
            try:
                scraped[idx] = await inspector(page, ch, quick=quick)
            except Exception:
                scraped[idx] = {"status": "error"}
    finally:
        try:
            await page.close()
        except Exception:
            pass

    merged, reports, blocked = merge_channel_metrics(account_info, scraped)
    updated_count = sum(1 for r in reports if r.get("status") == "ok")
    return {
        "ok": True,
        "updated_count": updated_count,
        "account_info": merged,
        "channels": reports,
        "blocked": blocked,
    }


async def sync_profile_metrics_over_cdp(
    cdp_url: str,
    account_info: Dict[str, Any],
    *,
    quick: bool = False,
) -> Dict[str, Any]:
    """Connect over CDP to an already-open HBrowser profile and sync its channel metrics."""
    try:
        from patchright.async_api import async_playwright
    except ImportError:
        from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(cdp_url)
        try:
            context = browser.contexts[0] if browser.contexts else await browser.new_context()
            return await sync_account_metrics_on_context(context, account_info, quick=quick)
        finally:
            try:
                await browser.close()
            except Exception:
                pass
