"""Multi-platform AI Niche Scout package for HBrowser."""
from .analyzer import analyze_with_llm, compute_base_viral_score, load_llm_config
from .crawlers import crawl_campaign, set_cdp_window_state
from .hvideo_bridge import (
    build_hvideo_project_payload,
    check_hvideo_health,
    ensure_hvideo_running,
    push_candidate_to_hvideo,
)
from .models import (
    CDP_REQUIRED_PLATFORMS,
    SCOUT_PLATFORMS,
    ScoutCampaign,
    ScoutCandidate,
    canonical_id,
    detect_scout_platform,
    parse_compact_count,
)
from .niche_intel import collect_niche_context, normalize_niche_seed, suggest_niche_strategy

__all__ = [
    "CDP_REQUIRED_PLATFORMS",
    "SCOUT_PLATFORMS",
    "ScoutCampaign",
    "ScoutCandidate",
    "analyze_with_llm",
    "build_hvideo_project_payload",
    "canonical_id",
    "check_hvideo_health",
    "collect_niche_context",
    "compute_base_viral_score",
    "crawl_campaign",
    "detect_scout_platform",
    "ensure_hvideo_running",
    "load_llm_config",
    "normalize_niche_seed",
    "parse_compact_count",
    "push_candidate_to_hvideo",
    "set_cdp_window_state",
    "suggest_niche_strategy",
]
