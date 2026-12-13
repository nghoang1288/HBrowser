"""Data models and safety clamps for the Profile Warm-up & Niche Feed Browsing engine."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


SUPPORTED_WARMUP_PLATFORMS: tuple[str, ...] = ("facebook", "instagram", "tiktok", "threads")
VALID_BROWSE_MODES: tuple[str, ...] = ("mixed", "feed_only", "search_seed")
VALID_LLM_PROVIDERS: tuple[str, ...] = ("bonsai_local", "ollama", "openai_compat", "hvideo_shared")
VALID_DECISION_MODES: tuple[str, ...] = ("hybrid", "llm_all", "rules_only")


def _clean_str_list(raw: Any, limit: int = 40) -> List[str]:
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    seen: set[str] = set()
    for item in raw:
        s = str(item or "").strip()
        low = s.lower()
        if s and low not in seen:
            seen.add(low)
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _clamp_float(val: Any, default: float, lo: float, hi: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        num = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


@dataclass
class LlmBrainConfig:
    enabled: bool = True
    provider: str = "bonsai_local"
    base_url: str = "http://127.0.0.1:11435/v1"
    model: str = "default"
    api_key: str = ""
    timeout_sec: float = 15.0
    decision_mode: str = "hybrid"

    @classmethod
    def from_dict(cls, raw: Dict[str, Any] | None) -> "LlmBrainConfig":
        d = raw if isinstance(raw, dict) else {}
        provider = str(d.get("provider") or "bonsai_local").strip().lower()
        if provider not in VALID_LLM_PROVIDERS:
            provider = "bonsai_local"
        decision_mode = str(d.get("decision_mode") or "hybrid").strip().lower()
        if decision_mode not in VALID_DECISION_MODES:
            decision_mode = "hybrid"
        if provider == "bonsai_local":
            default_url = "http://127.0.0.1:11435/v1"
            default_model = "default"
        elif provider == "ollama":
            default_url = "http://127.0.0.1:11434"
            default_model = ""
        else:
            default_url = "http://127.0.0.1:1234/v1"
            default_model = ""
        base_url = str(d.get("base_url") or default_url).strip().rstrip("/")
        return cls(
            enabled=bool(d.get("enabled", True)),
            provider=provider,
            base_url=base_url or default_url,
            model=str(d.get("model") or default_model).strip(),
            api_key=str(d.get("api_key") or "").strip(),
            timeout_sec=_clamp_float(d.get("timeout_sec"), 15.0, 2.0, 60.0),
            decision_mode=decision_mode,
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class WarmupSettings:
    max_concurrent_per_ip: int = 4
    max_concurrent_total: int = 16
    background_minimized: bool = True
    auto_close_browser: bool = True
    auto_stop_bonsai_on_idle: bool = True
    auto_schedule_enabled: bool = False
    quiet_hours_start: int = 1
    quiet_hours_end: int = 6
    disabled_skills: List[str] = field(default_factory=list)
    llm: LlmBrainConfig = field(default_factory=LlmBrainConfig)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any] | None) -> "WarmupSettings":
        d = raw if isinstance(raw, dict) else {}
        return cls(
            max_concurrent_per_ip=_clamp_int(d.get("max_concurrent_per_ip"), 4, 1, 8),
            max_concurrent_total=_clamp_int(d.get("max_concurrent_total"), 16, 1, 32),
            background_minimized=bool(d.get("background_minimized", True)),
            auto_close_browser=bool(d.get("auto_close_browser", True)),
            auto_stop_bonsai_on_idle=bool(d.get("auto_stop_bonsai_on_idle", True)),
            auto_schedule_enabled=bool(d.get("auto_schedule_enabled", False)),
            quiet_hours_start=_clamp_int(d.get("quiet_hours_start"), 1, 0, 23),
            quiet_hours_end=_clamp_int(d.get("quiet_hours_end"), 6, 0, 23),
            disabled_skills=_clean_str_list(d.get("disabled_skills"), limit=50),
            llm=LlmBrainConfig.from_dict(d.get("llm")),
        )

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["llm"] = self.llm.to_dict()
        return data


@dataclass
class WarmupPlan:
    id: str
    name: str
    profile_id: str
    niche_preset_id: str = ""
    enabled: bool = True
    platforms: List[str] = field(default_factory=lambda: ["facebook", "instagram", "tiktok", "threads"])
    browse_mode: str = "mixed"
    include_keywords: List[str] = field(default_factory=list)
    exclude_keywords: List[str] = field(default_factory=list)
    seed_queries: List[str] = field(default_factory=list)
    niche_description: str = ""
    min_duration_min: float = 4.0
    max_duration_min: float = 7.0
    min_watch_sec: float = 12.0
    max_watch_sec: float = 45.0
    max_likes_per_platform: int = 5
    daily_like_cap_per_platform: int = 20
    like_probability: float = 0.65
    min_relevance_score: int = 60
    interval_hours: float = 8.0
    auto_learn_keywords: bool = True
    max_new_keywords_per_run: int = 2
    llm: LlmBrainConfig = field(default_factory=LlmBrainConfig)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "WarmupPlan":
        platforms_raw = raw.get("platforms") or list(SUPPORTED_WARMUP_PLATFORMS)
        platforms = [
            str(p).strip().lower()
            for p in platforms_raw
            if str(p).strip().lower() in SUPPORTED_WARMUP_PLATFORMS
        ]
        if not platforms:
            platforms = ["facebook", "instagram", "tiktok", "threads"]

        browse_mode = str(raw.get("browse_mode") or "mixed").strip().lower()
        if browse_mode not in VALID_BROWSE_MODES:
            browse_mode = "mixed"

        min_dur = _clamp_float(raw.get("min_duration_min"), 4.0, 0.5, 45.0)
        max_dur = _clamp_float(raw.get("max_duration_min"), 7.0, min_dur, 60.0)
        min_watch = _clamp_float(raw.get("min_watch_sec"), 12.0, 4.0, 90.0)
        max_watch = _clamp_float(raw.get("max_watch_sec"), 45.0, min_watch, 120.0)

        return cls(
            id=str(raw.get("id") or "warmup-plan"),
            name=str(raw.get("name") or "Warmup Plan").strip(),
            profile_id=str(raw.get("profile_id") or "").strip(),
            niche_preset_id=str(raw.get("niche_preset_id") or "").strip(),
            enabled=bool(raw.get("enabled", True)),
            platforms=list(dict.fromkeys(platforms)),
            browse_mode=browse_mode,
            include_keywords=_clean_str_list(raw.get("include_keywords"), limit=50),
            exclude_keywords=_clean_str_list(raw.get("exclude_keywords"), limit=50),
            seed_queries=_clean_str_list(raw.get("seed_queries"), limit=20),
            niche_description=str(raw.get("niche_description") or "").strip()[:500],
            min_duration_min=min_dur,
            max_duration_min=max_dur,
            min_watch_sec=min_watch,
            max_watch_sec=max_watch,
            max_likes_per_platform=_clamp_int(raw.get("max_likes_per_platform"), 5, 0, 15),
            daily_like_cap_per_platform=_clamp_int(raw.get("daily_like_cap_per_platform"), 20, 0, 40),
            like_probability=_clamp_float(raw.get("like_probability"), 0.65, 0.0, 0.9),
            min_relevance_score=_clamp_int(raw.get("min_relevance_score"), 60, 20, 95),
            interval_hours=_clamp_float(raw.get("interval_hours"), 8.0, 1.0, 168.0),
            auto_learn_keywords=bool(raw.get("auto_learn_keywords", True)),
            max_new_keywords_per_run=_clamp_int(raw.get("max_new_keywords_per_run"), 2, 0, 5),
            llm=LlmBrainConfig.from_dict(raw.get("llm")),
        )

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["llm"] = self.llm.to_dict()
        return data


@dataclass
class FeedItem:
    item_id: str
    platform: str
    author: str = ""
    text: str = ""
    hashtags: List[str] = field(default_factory=list)
    alt_text: str = ""
    is_video: bool = False
    video_duration_sec: float = 0.0
    is_sponsored: bool = False
    already_liked: bool = False
    url: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ActionDecision:
    relevant: bool
    score: int
    watch_ratio: float = 0.6
    should_like: bool = False
    expand_caption: bool = False
    reason: str = ""
    source: str = "rules"  # rules | local_llm | ad_filter
    new_keywords: List[str] = field(default_factory=list)
    idea_worthy: bool = False
    idea_hook: str = ""
    idea_angle: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class WarmupIdea:
    id: str
    plan_id: str
    profile_id: str
    platform: str
    author: str = ""
    source_url: str = ""
    original_text: str = ""
    score: int = 0
    hook: str = ""
    angle: str = ""
    new_keywords: List[str] = field(default_factory=list)
    is_video: bool = False
    video_duration_sec: float = 0.0
    discovered_at_ms: int = 0
    status: str = "new"  # new | queued_hvideo | dismissed
    hvideo_project_id: Optional[int] = None

    @classmethod
    def from_dict(cls, raw: Dict[str, Any] | None) -> "WarmupIdea":
        d = raw if isinstance(raw, dict) else {}
        proj = d.get("hvideo_project_id")
        return cls(
            id=str(d.get("id") or "").strip(),
            plan_id=str(d.get("plan_id") or "").strip(),
            profile_id=str(d.get("profile_id") or "").strip(),
            platform=str(d.get("platform") or "").strip().lower(),
            author=str(d.get("author") or "").strip(),
            source_url=str(d.get("source_url") or "").strip(),
            original_text=str(d.get("original_text") or "").strip(),
            score=_clamp_int(d.get("score"), 0, 0, 100),
            hook=str(d.get("hook") or "").strip(),
            angle=str(d.get("angle") or "").strip(),
            new_keywords=_clean_str_list(d.get("new_keywords"), limit=10),
            is_video=bool(d.get("is_video", False)),
            video_duration_sec=max(0.0, _clamp_float(d.get("video_duration_sec"), 0.0, 0.0, 36000.0)),
            discovered_at_ms=_clamp_int(d.get("discovered_at_ms"), 0, 0, 99_999_999_999_999),
            status=str(d.get("status") or "new").strip().lower(),
            hvideo_project_id=int(proj) if proj is not None else None,
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SkillManifest:
    id: str
    name: str
    version: str
    platform: str
    description: str
    capabilities: List[str] = field(default_factory=list)
    author: str = "HBrowser"
    source: str = "builtin"  # builtin | custom
    path: str = ""
    enabled: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PlatformRunStats:
    platform: str
    status: str = "ok"  # ok | blocked | skipped | failed
    viewed: int = 0
    watched_videos: int = 0
    matched: int = 0
    liked: int = 0
    skipped_ads: int = 0
    llm_calls: int = 0
    duration_sec: float = 0.0
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class WarmupSessionResult:
    plan_id: str
    profile_id: str
    dry_run: bool = False
    status: str = "ok"  # ok | partial | blocked | failed
    viewed: int = 0
    watched_videos: int = 0
    matched: int = 0
    liked: int = 0
    skipped_ads: int = 0
    llm_calls: int = 0
    duration_sec: float = 0.0
    blocked_platforms: List[str] = field(default_factory=list)
    platform_stats: List[PlatformRunStats] = field(default_factory=list)
    discovered_keywords: List[str] = field(default_factory=list)
    captured_ideas: List[WarmupIdea] = field(default_factory=list)
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["platform_stats"] = [p.to_dict() for p in self.platform_stats]
        data["captured_ideas"] = [i.to_dict() for i in self.captured_ideas]
        return data
