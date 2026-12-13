"""Niche intelligence: auto-discover keywords, competitor channels & trends from history, niche & live search."""
from __future__ import annotations

import csv
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote_plus

import httpx
import yt_dlp

from core.human_controller import emit_event
from .analyzer import _call_llm_json, _strip_json_response, load_llm_config
from .models import ScoutCampaign

_URL_RE = re.compile(r"https?://[^\s)\]>\"',]+")
_HANDLE_RE = re.compile(r"^@[A-Za-z0-9._-]{2,}$")
_LEADING_ZERO_NUM_RE = re.compile(r"\b([A-Za-z]{2,})\s*0+([1-9]\d*)\b")
_CN_PLATFORMS: frozenset[str] = frozenset({"douyin", "bilibili", "xiaohongshu"})


def normalize_niche_seed(raw_name: str) -> tuple[str, list[str]]:
    """Normalize shorthand niche/profile labels (e.g. 'GTA 06' -> 'GTA 6') into clean seed variants."""
    cleaned = re.sub(r"\s+", " ", str(raw_name or "")).strip()
    if not cleaned:
        return "viral shorts", ["viral shorts"]
    normalized = _LEADING_ZERO_NUM_RE.sub(r"\1 \2", cleaned).strip()
    variants: list[str] = []
    for cand in (normalized, cleaned):
        if cand and cand.lower() not in {v.lower() for v in variants}:
            variants.append(cand)
    return normalized, variants


def _discover_matching_page_dirs(seed: str, explicit_page_dir: str = "") -> list[Path]:
    dirs: list[Path] = []
    if explicit_page_dir:
        p = Path(explicit_page_dir)
        if p.is_dir():
            dirs.append(p)
    # Also scan HShort sibling workspaces when niche matches folder/watchlist keywords (e.g. GTA 6 -> vice-city-secrets)
    hshort_root = Path(r"E:\Code linh tinh\HShort")
    if hshort_root.is_dir():
        seed_tokens = [t.lower() for t in re.split(r"[^a-zA-Z0-9]+", seed) if len(t) >= 2]
        for sub in hshort_root.iterdir():
            if not sub.is_dir() or sub.name.startswith(".") or sub in dirs:
                continue
            if not ((sub / "scoreboard.csv").is_file() or (sub / "watchlist.md").is_file()):
                continue
            probe_text = sub.name.lower()
            for fname in ("watchlist.md", "trends.md", "campaigns.md"):
                fp = sub / fname
                if fp.is_file():
                    probe_text += "\n" + fp.read_text(encoding="utf-8", errors="ignore")[:800].lower()
            if not seed_tokens or any(tok in probe_text for tok in seed_tokens):
                dirs.append(sub)
    return dirs


def _read_outbox_history(outbox_dir: str, niche_preset_id: str = "") -> dict[str, Any]:
    titles: list[str] = []
    hooks: list[str] = []
    credits: list[str] = []
    hashtags: list[str] = []
    root = Path(outbox_dir) if outbox_dir else None
    if not root or not root.is_dir():
        return {"titles": titles, "hooks": hooks, "credits": credits, "hashtags": hashtags, "count": 0}

    count = 0
    for entry in sorted(root.iterdir(), key=lambda p: p.name, reverse=True):
        mf = entry / "publish_manifest.json"
        if not entry.is_dir() or not mf.is_file():
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if niche_preset_id and data.get("niche_id") and data.get("niche_id") != niche_preset_id:
            continue
        count += 1
        for key, bucket in (("title", titles), ("hook_text", hooks), ("credit", credits)):
            val = str(data.get(key) or "").strip()
            if val and val not in bucket:
                bucket.append(val)
        for tag in data.get("hashtags") or []:
            ts = str(tag).strip()
            if ts and ts not in hashtags:
                hashtags.append(ts)
        if count >= 40:
            break
    return {"titles": titles[:20], "hooks": hooks[:20], "credits": credits[:15], "hashtags": hashtags[:20], "count": count}


def _read_page_dir_signals(page_dirs: list[Path]) -> dict[str, Any]:
    hooks: list[str] = []
    credits: list[str] = []
    channels: list[str] = []
    trend_notes: list[str] = []
    post_count = 0

    for pdir in page_dirs:
        sb = pdir / "scoreboard.csv"
        if sb.is_file():
            try:
                with sb.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                    for row in csv.DictReader(fh):
                        post_count += 1
                        hk = str(row.get("hook") or "").strip()
                        cr = str(row.get("credit") or "").strip()
                        if hk and hk not in hooks:
                            hooks.append(hk)
                        if cr and cr not in credits:
                            credits.append(cr)
            except Exception:
                pass

        wl = pdir / "watchlist.md"
        if wl.is_file():
            try:
                text = wl.read_text(encoding="utf-8", errors="ignore")
                for url in _URL_RE.findall(text):
                    clean_u = url.rstrip(".,;|")
                    if any(dom in clean_u.lower() for dom in ("youtube.com/", "tiktok.com/", "douyin.com/", "facebook.com/", "bilibili.com/", "xiaohongshu.com/", "twitch.tv/")):
                        if clean_u not in channels:
                            channels.append(clean_u)
            except Exception:
                pass

        for doc_name in ("trends.md", "idea-bank.md"):
            dp = pdir / doc_name
            if dp.is_file():
                try:
                    snippet = dp.read_text(encoding="utf-8", errors="ignore")[:1200].strip()
                    if snippet:
                        trend_notes.append(f"[{doc_name}]\n{snippet}")
                except Exception:
                    pass

    return {
        "hooks": hooks[:25],
        "credits": credits[:15],
        "channels": channels[:20],
        "trend_notes": "\n\n".join(trend_notes)[:2000],
        "post_count": post_count,
    }


def collect_niche_context(
    *,
    niche_name: str = "",
    profile_name: str = "",
    campaign: ScoutCampaign | None = None,
    outbox_dir: str = "",
    page_dir: str = "",
    history_path: str = "",
    scout_state_path: str = "",
) -> dict[str, Any]:
    """Aggregate niche identity, profile name, posting history, watchlist channels, and past viral hits."""
    raw_seed = niche_name or (campaign.name if campaign else "") or profile_name or "viral shorts"
    seed, seed_variants = normalize_niche_seed(raw_seed)
    niche_preset_id = campaign.niche_preset_id if campaign else ""

    outbox_info = _read_outbox_history(outbox_dir, niche_preset_id=niche_preset_id)
    page_dirs = _discover_matching_page_dirs(seed, explicit_page_dir=page_dir)
    page_info = _read_page_dir_signals(page_dirs)

    history_count = outbox_info["count"] + page_info["post_count"]
    if history_path and Path(history_path).is_file():
        try:
            hdata = json.loads(Path(history_path).read_text(encoding="utf-8"))
            recs = hdata.get("records") if isinstance(hdata, dict) else {}
            if isinstance(recs, dict):
                history_count = max(history_count, len(recs))
        except Exception:
            pass

    proven_channels: list[str] = list(page_info["channels"])
    proven_titles: list[str] = []
    if scout_state_path and Path(scout_state_path).is_file():
        try:
            sdata = json.loads(Path(scout_state_path).read_text(encoding="utf-8"))
            for c in sdata.get("candidates") or []:
                if not isinstance(c, dict):
                    continue
                if campaign and c.get("campaign_id") not in ("", campaign.id):
                    continue
                if int(c.get("viral_score") or 0) >= 70:
                    au = str(c.get("author_url") or "").strip()
                    if au.startswith("http") and au not in proven_channels:
                        proven_channels.append(au)
                    tt = str(c.get("title") or "").strip()
                    if tt and tt not in proven_titles:
                        proven_titles.append(tt)
        except Exception:
            pass

    for cr in [*page_info["credits"], *outbox_info["credits"]]:
        if _HANDLE_RE.match(cr):
            yt_url = f"https://www.youtube.com/{cr}"
            if yt_url not in proven_channels:
                proven_channels.append(yt_url)

    return {
        "raw_niche": raw_seed,
        "seed": seed,
        "seed_variants": seed_variants,
        "profile_name": profile_name,
        "history_count": history_count,
        "posted_hooks": list(dict.fromkeys([*page_info["hooks"], *outbox_info["hooks"]]))[:25],
        "posted_titles": outbox_info["titles"][:15],
        "posted_credits": list(dict.fromkeys([*page_info["credits"], *outbox_info["credits"]]))[:15],
        "posted_hashtags": outbox_info["hashtags"][:15],
        "known_channels": proven_channels[:25],
        "viral_hits": proven_titles[:15],
        "trend_notes": page_info["trend_notes"],
    }


def probe_live_trends(seed_query: str, platforms: list[str] | None = None) -> dict[str, Any]:
    """Fetch real-time YouTube Autocomplete suggestions and active trending channels via yt-dlp."""
    del platforms
    autocomplete: list[str] = []
    live_titles: list[str] = []
    live_channels: list[dict[str, str]] = []

    queries = [seed_query, f"{seed_query} shorts", f"{seed_query} secrets", f"{seed_query} 2026"]
    try:
        with httpx.Client(timeout=4.0) as client:
            for q in queries:
                r = client.get(f"https://suggestqueries.google.com/complete/search?client=firefox&ds=yt&q={quote_plus(q)}")
                if r.status_code != 200:
                    continue
                payload = r.json()
                suggestions = payload[1] if isinstance(payload, list) and len(payload) > 1 and isinstance(payload[1], list) else []
                for item in suggestions[:6]:
                    s = str(item or "").strip()
                    if s and s.lower() not in {a.lower() for a in autocomplete}:
                        autocomplete.append(s)
    except Exception:
        pass

    try:
        search_url = f"https://www.youtube.com/results?search_query={quote_plus(seed_query)}&sp=CAI%253D"
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": "in_playlist",
            "playlistend": 10,
            "ignoreerrors": True,
            "socket_timeout": 6,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(search_url, download=False)
        for entry in (info or {}).get("entries") or []:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title") or "").strip()
            ch_name = str(entry.get("channel") or entry.get("uploader") or "").strip()
            ch_url = str(entry.get("channel_url") or entry.get("uploader_url") or "").strip()
            if title and title not in live_titles:
                live_titles.append(title)
            if ch_url and not any(c["url"] == ch_url for c in live_channels):
                live_channels.append({"name": ch_name or ch_url, "url": ch_url})
    except Exception:
        pass

    return {
        "autocomplete_queries": autocomplete[:15],
        "live_titles": live_titles[:10],
        "live_channels": live_channels[:10],
    }


def _dedupe_strs(items: list[str], limit: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        s = str(raw or "").strip()
        low = s.lower()
        if s and low not in seen:
            seen.add(low)
            out.append(s)
        if len(out) >= limit:
            break
    return out


def suggest_niche_strategy(
    *,
    campaign: ScoutCampaign,
    niche_name: str = "",
    profile_name: str = "",
    outbox_dir: str = "",
    page_dir: str = "",
    history_path: str = "",
    scout_state_path: str = "",
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe_path: str = r"D:\Hvideo-Portable\Hvideo.exe",
) -> dict[str, Any]:
    """Use posting history, niche/profile identity, live trends, and LLM to generate keywords & competitor channels."""
    emit_event("scout_log", platform="ai", message="Đang đọc lịch sử đăng, watchlist & quét xu hướng thực tế...")
    ctx = collect_niche_context(
        niche_name=niche_name,
        profile_name=profile_name,
        campaign=campaign,
        outbox_dir=outbox_dir,
        page_dir=page_dir,
        history_path=history_path,
        scout_state_path=scout_state_path,
    )
    trends = probe_live_trends(ctx["seed"], campaign.platforms)

    verified_channel_pool = _dedupe_strs(
        [*ctx["known_channels"], *(c["url"] for c in trends["live_channels"])],
        limit=25,
    )
    needs_cn = any(p in _CN_PLATFORMS for p in campaign.platforms)
    is_en = str(getattr(campaign, "target_lang", "vi") or "vi").strip().lower().startswith("en")

    if is_en:
        kw_rule = (
            '- "keywords": array of 6-10 high-viral search keywords. '
            + (
                "Include 3-4 Simplified Chinese search keywords for Douyin/Bilibili AND 4-6 high-viral US English search keywords.\n"
                if needs_cn
                else "Include 6-10 high-viral US English search keywords.\n"
            )
        )
        angles_rule = '- "trending_angles": array of 3-5 fresh US English content ideas/angles NOT yet covered in posted_hooks.\n'
    else:
        kw_rule = (
            '- "keywords": array of 6-10 high-viral search keywords. '
            + (
                "Include 2-3 Simplified Chinese search keywords suitable for Douyin/Bilibili/Xiaohongshu AND English/Vietnamese keywords.\n"
                if needs_cn
                else "Include English and Vietnamese search keywords.\n"
            )
        )
        angles_rule = '- "trending_angles": array of 3-5 fresh Vietnamese content ideas/angles NOT yet covered in posted_hooks.\n'

    prompt = (
        "You are a senior short-video Niche Strategist (TikTok, YouTube Shorts, Facebook Reels, Douyin, Bilibili, Xiaohongshu).\n"
        "Analyze the user's Niche, Profile, Past Posting History (so we avoid repeating already-covered clips and target winning formats), "
        "and Live Trending Queries/Channels below.\n"
        "Return ONLY valid JSON with exact keys:\n"
        '- "normalized_niche": clean canonical niche name (e.g. "GTA 6")\n'
        + kw_rule
        + '- "competitor_channels": array of 5-10 competitor channel URLs chosen STRICTLY from the verified_channel_pool below (do NOT invent fake URLs).\n'
        + angles_rule
        + '- "summary": concise 1-2 sentence Vietnamese strategy summary.\n\n'
        f"Context:\n{json.dumps({'niche': ctx['seed'], 'profile_name': profile_name, 'target_lang': getattr(campaign, 'target_lang', 'vi'), 'target_source_platforms': campaign.platforms, 'history_count': ctx['history_count'], 'posted_hooks': ctx['posted_hooks'][:12], 'posted_credits': ctx['posted_credits'], 'autocomplete_queries': trends['autocomplete_queries'], 'live_titles': trends['live_titles'], 'verified_channel_pool': verified_channel_pool, 'trend_notes': ctx['trend_notes'][:800]}, ensure_ascii=False)}"
    )

    llm_cfg = load_llm_config(hvideo_url=hvideo_url, hvideo_exe_path=hvideo_exe_path)
    raw = _call_llm_json(prompt, llm_cfg)

    seed = ctx["seed"]
    fallback_keywords = _dedupe_strs(
        [
            seed,
            *trends["autocomplete_queries"][:6],
            f"{seed} secrets",
            f"{seed} leaks",
            f"{seed} details",
        ],
        limit=10,
    )
    fallback_channels = verified_channel_pool[:10]
    fallback_angles = [
        f"Chi tiết ẩn mới nhất về {seed} mà ít người để ý",
        f"So sánh đồ họa & gameplay rò rỉ mới của {seed}",
        f"Giải mã giả thuyết & bí mật đang hot trong cộng đồng {seed}",
    ]

    result: dict[str, Any] = {
        "normalized_niche": seed,
        "keywords": fallback_keywords,
        "competitor_channels": fallback_channels,
        "trending_angles": fallback_angles,
        "summary": (
            f"Đã tổng hợp từ {ctx['history_count']} bài đăng/log lịch sử và {len(trends['autocomplete_queries'])} xu hướng tìm kiếm mới cho ngách {seed}."
        ),
        "history_count": ctx["history_count"],
    }

    if raw:
        try:
            parsed = json.loads(_strip_json_response(raw))
            if isinstance(parsed, dict):
                norm = str(parsed.get("normalized_niche") or seed).strip()
                kw_list = _dedupe_strs([str(x) for x in (parsed.get("keywords") or [])], limit=10)
                # Keep only grounded URLs (in pool or explicitly http URL matching known platform domains)
                pool_low = {u.lower() for u in verified_channel_pool}
                raw_chs = [str(x).strip() for x in (parsed.get("competitor_channels") or []) if str(x).strip()]
                grounded_chs = [u for u in raw_chs if u.lower() in pool_low]
                if not grounded_chs:
                    grounded_chs = fallback_channels
                else:
                    grounded_chs = _dedupe_strs([*grounded_chs, *fallback_channels], limit=10)
                angles = _dedupe_strs([str(x) for x in (parsed.get("trending_angles") or [])], limit=5)
                summary = str(parsed.get("summary") or "").strip()

                if norm:
                    result["normalized_niche"] = norm
                if kw_list:
                    result["keywords"] = kw_list
                if grounded_chs:
                    result["competitor_channels"] = grounded_chs
                if angles:
                    result["trending_angles"] = angles
                if summary:
                    result["summary"] = summary
        except Exception:
            pass

    return result
