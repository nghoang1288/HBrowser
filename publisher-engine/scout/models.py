"""Data models and normalization helpers for the multi-platform AI Niche Scout engine."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

SCOUT_PLATFORMS: tuple[str, ...] = (
    "tiktok",
    "douyin",
    "youtube",
    "facebook",
    "bilibili",
    "xiaohongshu",
)

CDP_REQUIRED_PLATFORMS: frozenset[str] = frozenset({"tiktok", "douyin", "facebook", "xiaohongshu"})

_COUNT_TOKEN_RE = re.compile(
    r"([0-9]+(?:[.,][0-9]+)*)\s*(억|亿|万|w|tr|triệu|nghìn|ngàn|k|m|b|n)?",
    re.IGNORECASE,
)


def parse_compact_count(raw: Any) -> int:
    """Parse numeric and localized compact counters (e.g. 12.5K, 3.4万, 1,3 Tr, 5,2 N) into integers."""
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, (int, float)):
        return max(0, int(raw))
    txt = str(raw).strip()
    if not txt:
        return 0
    # Strip trailing non-unit words like "views", "lượt xem", "点赞"
    low = txt.lower().replace("\u00a0", " ")
    m = _COUNT_TOKEN_RE.search(low)
    if not m:
        digits = re.sub(r"[^0-9]", "", low)
        return int(digits) if digits else 0

    num_str = m.group(1)
    unit = (m.group(2) or "").lower()

    if unit:
        # With an explicit unit suffix, comma is almost always a decimal separator (e.g. "1,3 Tr", "5,2 N")
        num_str = num_str.replace(",", ".")
        try:
            val = float(num_str)
        except ValueError:
            return 0
        mult = {
            "k": 1_000,
            "n": 1_000,
            "nghìn": 1_000,
            "ngàn": 1_000,
            "w": 10_000,
            "万": 10_000,
            "m": 1_000_000,
            "tr": 1_000_000,
            "triệu": 1_000_000,
            "亿": 100_000_000,
            "억": 100_000_000,
            "b": 1_000_000_000,
        }.get(unit, 1)
        return max(0, int(round(val * mult)))

    # Pure number without unit: treat "1,234,567" or "1.234.567" as grouped thousands when 3 digits follow
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", num_str):
        return int(re.sub(r"[.,]", "", num_str))
    try:
        return max(0, int(float(num_str.replace(",", "."))))
    except ValueError:
        return 0


def detect_scout_platform(url: str) -> str:
    """Detect source platform identifier from a channel or video URL."""
    host = urlparse(str(url or "").strip().lower()).netloc
    if "tiktok.com" in host:
        return "tiktok"
    if "douyin.com" in host or "iesdouyin.com" in host:
        return "douyin"
    if "youtube.com" in host or "youtu.be" in host:
        return "youtube"
    if "facebook.com" in host or "fb.watch" in host or "fb.com" in host:
        return "facebook"
    if "bilibili.com" in host or "b23.tv" in host:
        return "bilibili"
    if "xiaohongshu.com" in host or "xhslink.com" in host:
        return "xiaohongshu"
    if "instagram.com" in host:
        return "instagram"
    if "threads.com" in host or "threads.net" in host:
        return "threads"
    if "x.com" in host or "twitter.com" in host:
        return "x"
    return ""


def filter_target_platforms(
    targets: list[str],
    source_platform: str = "",
    source_url: str = "",
    avoid_same_platform: bool = True,
) -> list[str]:
    """Normalize target publish platforms and optionally exclude the candidate's source platform."""
    raw_items = targets if targets else ["tiktok", "youtube", "facebook"]
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        p = str(item or "").strip().lower()
        if p and p not in seen:
            seen.add(p)
            normalized.append(p)
    if not normalized:
        normalized = ["tiktok", "youtube", "facebook"]
    src = str(source_platform or "").strip().lower() or detect_scout_platform(source_url)
    if avoid_same_platform and src:
        return [p for p in normalized if p != src]
    return normalized


def _extract_video_key(platform: str, url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    qs = parse_qs(parsed.query)
    if platform == "youtube":
        if "youtu.be" in parsed.netloc.lower() and parsed.path.strip("/"):
            return parsed.path.strip("/").split("/")[0]
        if "v" in qs and qs["v"]:
            return qs["v"][0]
        m = re.search(r"/(?:shorts|live|embed)/([A-Za-z0-9_-]{6,})", parsed.path)
        if m:
            return m.group(1)
    elif platform in {"tiktok", "douyin"}:
        m = re.search(r"/(?:video|note)/(\d{8,25})", parsed.path)
        if m:
            return m.group(1)
        if "modal_id" in qs and qs["modal_id"]:
            return qs["modal_id"][0]
    elif platform == "facebook":
        m = re.search(r"/(?:reel|videos)/(\d{6,25})", parsed.path)
        if m:
            return m.group(1)
        if "v" in qs and qs["v"]:
            return qs["v"][0]
    elif platform == "bilibili":
        m = re.search(r"/(BV[0-9A-Za-z]{8,14}|av\d+)", parsed.path, re.IGNORECASE)
        if m:
            return m.group(1)
    elif platform == "xiaohongshu":
        m = re.search(r"/(?:explore|item)/([0-9a-fA-F]{16,32})", parsed.path)
        if m:
            return m.group(1)
    return ""


def canonical_id(platform: str, url: str, external_id: str = "") -> str:
    """Build deterministic deduplication ID for a discovered video candidate."""
    plat = str(platform or "web").strip().lower()
    ext = str(external_id or "").strip() or _extract_video_key(plat, url)
    if ext:
        return f"{plat}:{ext}"
    digest = hashlib.sha1(str(url or "").strip().encode("utf-8")).hexdigest()[:16]
    return f"{plat}:{digest}"


@dataclass
class ScoutCampaign:
    """Configuration for one Niche Trend Radar & Auto-Pipeline campaign."""

    id: str
    name: str
    niche_preset_id: str = ""
    profile_id: str = ""
    platforms: list[str] = field(default_factory=lambda: ["tiktok", "douyin", "youtube"])
    keywords: list[str] = field(default_factory=list)
    channel_urls: list[str] = field(default_factory=list)
    min_viral_score: int = 75
    max_per_run: int = 3
    interval_minutes: int = 60
    auto_push_hvideo: bool = True
    auto_schedule_publish: bool = True
    target_publish_platforms: list[str] = field(default_factory=lambda: ["tiktok", "youtube", "facebook"])
    max_age_hours: float = 168.0
    max_duration_sec: float = 600.0
    per_source_limit: int = 12
    enabled: bool = True
    last_run_ms: int = 0
    auto_ai_keywords: bool = True
    last_ai_summary: str = ""
    trending_angles: list[str] = field(default_factory=list)
    target_lang: str = "vi"
    avoid_same_platform_repost: bool = True
    highlight_mode: bool = True
    tts_engine: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScoutCampaign":
        plats = [
            str(p).strip().lower()
            for p in (data.get("platforms") or [])
            if str(p).strip().lower() in SCOUT_PLATFORMS
        ]
        target_plats = [
            str(p).strip().lower()
            for p in (data.get("target_publish_platforms") or ["tiktok", "youtube", "facebook"])
            if str(p).strip()
        ]
        keywords = [str(k).strip() for k in (data.get("keywords") or []) if str(k).strip()]
        channels = [str(u).strip() for u in (data.get("channel_urls") or []) if str(u).strip()]
        name_str = str(data.get("name") or "Chiến dịch Niche").strip()
        raw_lang = str(data.get("target_lang") or "").strip().lower()
        if raw_lang in {"en", "en-us", "us", "english"}:
            target_lang = "en"
        elif raw_lang in {"vi", "vi-vn", "vn"}:
            target_lang = "vi"
        elif re.search(r"\b(us|usa|english|en-us)\b", name_str, re.IGNORECASE):
            target_lang = "en"
        else:
            target_lang = "vi"
        return cls(
            id=str(data.get("id") or "").strip() or f"camp-{int(time.time())}",
            name=name_str,
            niche_preset_id=str(data.get("niche_preset_id") or "").strip(),
            profile_id=str(data.get("profile_id") or "").strip(),
            platforms=plats or ["youtube"],
            keywords=keywords,
            channel_urls=channels,
            min_viral_score=max(0, min(100, int(data.get("min_viral_score", 75) or 75))),
            max_per_run=max(1, min(30, int(data.get("max_per_run", 3) or 3))),
            interval_minutes=max(5, int(data.get("interval_minutes", 60) or 60)),
            auto_push_hvideo=bool(data.get("auto_push_hvideo", True)),
            auto_schedule_publish=bool(data.get("auto_schedule_publish", True)),
            target_publish_platforms=target_plats or ["tiktok", "youtube", "facebook"],
            max_age_hours=max(1.0, float(data.get("max_age_hours", 168.0) or 168.0)),
            max_duration_sec=max(0.0, float(data.get("max_duration_sec", 600.0) if data.get("max_duration_sec") is not None else 600.0)),
            per_source_limit=max(1, min(100, int(data.get("per_source_limit", 12) or 12))),
            enabled=bool(data.get("enabled", True)),
            last_run_ms=int(data.get("last_run_ms", 0) or 0),
            auto_ai_keywords=bool(data.get("auto_ai_keywords", True)),
            last_ai_summary=str(data.get("last_ai_summary") or "").strip(),
            trending_angles=[str(a).strip() for a in (data.get("trending_angles") or []) if str(a).strip()],
            target_lang=target_lang,
            avoid_same_platform_repost=bool(data.get("avoid_same_platform_repost", True)),
            highlight_mode=bool(data.get("highlight_mode", True) if data.get("highlight_mode") is not None else True),
            tts_engine=str(data.get("tts_engine") or "").strip().lower(),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScoutCandidate:
    """Normalized candidate video metadata, viral metrics, AI evaluation, and pipeline status."""

    id: str
    platform: str
    url: str
    title: str
    campaign_id: str = ""
    niche_id: str = ""
    download_url: str = ""
    author: str = ""
    author_url: str = ""
    thumbnail_url: str = ""
    views: int = 0
    likes: int = 0
    comments: int = 0
    shares: int = 0
    duration_sec: float = 0.0
    published_at: float = 0.0
    age_hours: float = 24.0
    views_per_hour: float = 0.0
    engagement_rate: float = 0.0
    has_heatmap: bool = False
    base_viral_score: int = 0
    viral_score: int = 0
    ai_verdict: str = "pending"
    ai_title_vi: str = ""
    ai_hook_vi: str = ""
    ai_hashtags: list[str] = field(default_factory=list)
    ai_reason: str = ""
    hvideo_project_id: int | None = None
    status: str = "discovered"
    discovered_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScoutCandidate":
        plat = str(data.get("platform") or "youtube").strip().lower()
        url = str(data.get("url") or "").strip()
        cid = str(data.get("id") or "").strip() or canonical_id(plat, url)
        proj_id = data.get("hvideo_project_id")
        return cls(
            id=cid,
            platform=plat,
            url=url,
            title=str(data.get("title") or "").strip(),
            campaign_id=str(data.get("campaign_id") or "").strip(),
            niche_id=str(data.get("niche_id") or "").strip(),
            download_url=str(data.get("download_url") or "").strip(),
            author=str(data.get("author") or "").strip(),
            author_url=str(data.get("author_url") or "").strip(),
            thumbnail_url=str(data.get("thumbnail_url") or "").strip(),
            views=max(0, int(data.get("views", 0) or 0)),
            likes=max(0, int(data.get("likes", 0) or 0)),
            comments=max(0, int(data.get("comments", 0) or 0)),
            shares=max(0, int(data.get("shares", 0) or 0)),
            duration_sec=max(0.0, float(data.get("duration_sec", 0.0) or 0.0)),
            published_at=max(0.0, float(data.get("published_at", 0.0) or 0.0)),
            age_hours=max(0.25, float(data.get("age_hours", 24.0) or 24.0)),
            views_per_hour=max(0.0, float(data.get("views_per_hour", 0.0) or 0.0)),
            engagement_rate=max(0.0, float(data.get("engagement_rate", 0.0) or 0.0)),
            has_heatmap=bool(data.get("has_heatmap", False)),
            base_viral_score=max(0, min(100, int(data.get("base_viral_score", 0) or 0))),
            viral_score=max(0, min(100, int(data.get("viral_score", 0) or 0))),
            ai_verdict=str(data.get("ai_verdict") or "pending").strip(),
            ai_title_vi=str(data.get("ai_title_vi") or "").strip(),
            ai_hook_vi=str(data.get("ai_hook_vi") or "").strip(),
            ai_hashtags=[str(t).strip() for t in (data.get("ai_hashtags") or []) if str(t).strip()],
            ai_reason=str(data.get("ai_reason") or "").strip(),
            hvideo_project_id=int(proj_id) if proj_id is not None else None,
            status=str(data.get("status") or "discovered").strip(),
            discovered_at_ms=int(data.get("discovered_at_ms") or int(time.time() * 1000)),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
