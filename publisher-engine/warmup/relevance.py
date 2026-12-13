"""Two-layer relevance scoring (deterministic Vietnamese/EN rules + Local LLM) and rolling history dedup."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from typing import Any, Dict, List, Optional

from .llm_brain import decide_post_action
from .models import ActionDecision, FeedItem, WarmupPlan

_AD_MARKERS: tuple[str, ...] = (
    "sponsored",
    "duoc tai tro",
    "quang cao",
    "promoted",
    "paid partnership",
    "tai tro boi",
    "shop now",
    "mua ngay",
    "dat hang ngay",
    "choi ngay khong can tai",
    "nap lan dau",
    "dang ky ngay",
)
_SPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[a-z0-9_#]+")


def normalize_text(text: str) -> str:
    """Fold Vietnamese diacritics & lowercase for fast matching."""
    raw = str(text or "").replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", raw)
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return _SPACE_RE.sub(" ", stripped.lower()).strip()


def is_ad_text(text: str) -> bool:
    norm = normalize_text(text)
    if not norm:
        return False
    return any(marker in norm for marker in _AD_MARKERS)


def canonical_feed_item_id(platform: str, raw_id: str, author: str, text: str) -> str:
    rid = str(raw_id or "").strip()
    if rid:
        return f"{platform}:{rid}"
    sig = f"{platform}|{normalize_text(author)[:40]}|{normalize_text(text)[:120]}"
    digest = hashlib.sha1(sig.encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"{platform}:h_{digest}"


def _phrase_matches(norm_blob: str, tokens_set: set[str], kw: str) -> bool:
    nkw = normalize_text(kw).lstrip("#")
    if not nkw:
        return False
    if " " in nkw:
        return nkw in norm_blob
    if nkw in tokens_set:
        return True
    return len(nkw) >= 4 and nkw in norm_blob


def score_deterministic(item: FeedItem, plan: WarmupPlan) -> ActionDecision:
    """Fast 0ms rule-based scorer for sponsored ads, exclude keywords, and niche keywords."""
    if item.is_sponsored or is_ad_text(item.text):
        return ActionDecision(
            relevant=False,
            score=0,
            watch_ratio=0.1,
            should_like=False,
            expand_caption=False,
            reason="Bỏ qua bài quảng cáo / tài trợ",
            source="ad_filter",
        )

    blob_parts = [item.text, " ".join(item.hashtags), item.author, item.alt_text]
    norm_blob = normalize_text(" ".join(p for p in blob_parts if p))
    tokens = set(_WORD_RE.findall(norm_blob))
    norm_tags = {normalize_text(h).lstrip("#") for h in item.hashtags if h}

    for ex in plan.exclude_keywords:
        if _phrase_matches(norm_blob, tokens, ex):
            return ActionDecision(
                relevant=False,
                score=0,
                watch_ratio=0.15,
                should_like=False,
                expand_caption=False,
                reason=f"Loại trừ theo từ khóa '{ex}'",
                source="rules",
            )

    keywords = list(dict.fromkeys([*plan.include_keywords, *plan.seed_queries]))
    if not keywords:
        # No keywords set yet: watch lightly without aggressive liking.
        base = 45 if item.is_video else 35
        return ActionDecision(
            relevant=False,
            score=base,
            watch_ratio=0.4,
            should_like=False,
            expand_caption=False,
            reason="Chưa cấu hình từ khóa niche",
            source="rules",
        )

    matched_terms: List[str] = []
    score = 15
    for kw in keywords:
        nkw = normalize_text(kw).lstrip("#")
        if not nkw:
            continue
        if nkw in norm_tags:
            matched_terms.append(kw)
            score += 36
        elif _phrase_matches(norm_blob, tokens, kw):
            matched_terms.append(kw)
            score += 32 if " " in nkw else 26

    # Bonus if niche description tokens also overlap meaningfully.
    if plan.niche_description:
        desc_tokens = [t for t in _WORD_RE.findall(normalize_text(plan.niche_description)) if len(t) >= 4]
        overlap = sum(1 for t in set(desc_tokens) if t in tokens)
        score += min(18, overlap * 6)

    score = max(0, min(100, score if matched_terms else min(score, 25)))
    relevant = score >= plan.min_relevance_score
    watch_ratio = 0.78 if score >= 80 else (0.58 if relevant else 0.22)
    reason = (
        f"Khớp từ khóa: {', '.join(matched_terms[:3])}"
        if matched_terms
        else "Không khớp từ khóa niche"
    )
    return ActionDecision(
        relevant=relevant,
        score=score,
        watch_ratio=watch_ratio,
        should_like=relevant,
        expand_caption=relevant and len(item.text or "") > 110,
        reason=reason,
        source="rules",
    )


def evaluate_item(
    item: FeedItem,
    plan: WarmupPlan,
    recent_context: Optional[Dict[str, Any]] = None,
    *,
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe_path: str = "",
) -> ActionDecision:
    """Evaluate a feed post with Layer 1 rules first, then optional Local LLM nuance."""
    det = score_deterministic(item, plan)
    if det.source == "ad_filter" or det.score == 0:
        return det

    if not plan.llm.enabled or plan.llm.decision_mode == "rules_only":
        return det

    has_signal = len((item.text or "").strip()) >= 8 or len((item.alt_text or "").strip()) >= 8 or bool(item.hashtags)
    if not has_signal:
        return det

    should_ask_llm = (
        plan.llm.decision_mode == "llm_all"
        or det.score >= 15
    )
    if not should_ask_llm:
        return det

    llm_dec = decide_post_action(
        item,
        plan,
        det.score,
        recent_context,
        hvideo_url=hvideo_url,
        hvideo_exe_path=hvideo_exe_path,
    )
    if llm_dec is None:
        return det
    return llm_dec


class WarmupHistoryStore:
    """Persistent seen-item deduplication and daily like/view quota tracker."""

    MAX_SEEN_PER_BUCKET = 2000
    MAX_DAYS_KEPT = 14

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: Dict[str, Any] = {"seen": {}, "daily": {}}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data["seen"] = raw.get("seen") if isinstance(raw.get("seen"), dict) else {}
                self.data["daily"] = raw.get("daily") if isinstance(raw.get("daily"), dict) else {}
        except Exception:
            pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Prune old daily buckets to keep file compact.
        daily = self.data.get("daily") or {}
        if len(daily) > self.MAX_DAYS_KEPT:
            for old_key in sorted(daily.keys())[: len(daily) - self.MAX_DAYS_KEPT]:
                daily.pop(old_key, None)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _bucket(profile_id: str, platform: str) -> str:
        return f"{profile_id}:{platform}".lower()

    @staticmethod
    def today_key() -> str:
        return datetime.now().strftime("%Y-%m-%d")

    def has_seen(self, profile_id: str, platform: str, item_id: str) -> bool:
        bucket = self._bucket(profile_id, platform)
        seen_list = self.data["seen"].get(bucket) or []
        return item_id in seen_list

    def mark_seen(self, profile_id: str, platform: str, item_id: str) -> None:
        if not item_id:
            return
        bucket = self._bucket(profile_id, platform)
        seen_list: List[str] = list(self.data["seen"].get(bucket) or [])
        if item_id not in seen_list:
            seen_list.append(item_id)
        if len(seen_list) > self.MAX_SEEN_PER_BUCKET:
            seen_list = seen_list[-self.MAX_SEEN_PER_BUCKET :]
        self.data["seen"][bucket] = seen_list

    def get_daily_stats(self, profile_id: str, platform: str) -> Dict[str, int]:
        day = self.today_key()
        bucket = self._bucket(profile_id, platform)
        day_map = self.data["daily"].get(day) or {}
        row = day_map.get(bucket) or {}
        return {
            "viewed": int(row.get("viewed", 0)),
            "watched_videos": int(row.get("watched_videos", 0)),
            "matched": int(row.get("matched", 0)),
            "liked": int(row.get("liked", 0)),
            "skipped_ads": int(row.get("skipped_ads", 0)),
        }

    def increment_daily(
        self,
        profile_id: str,
        platform: str,
        *,
        viewed: int = 0,
        watched_videos: int = 0,
        matched: int = 0,
        liked: int = 0,
        skipped_ads: int = 0,
    ) -> None:
        day = self.today_key()
        bucket = self._bucket(profile_id, platform)
        day_map = self.data["daily"].setdefault(day, {})
        row = day_map.setdefault(
            bucket,
            {"viewed": 0, "watched_videos": 0, "matched": 0, "liked": 0, "skipped_ads": 0},
        )
        row["viewed"] = int(row.get("viewed", 0)) + viewed
        row["watched_videos"] = int(row.get("watched_videos", 0)) + watched_videos
        row["matched"] = int(row.get("matched", 0)) + matched
        row["liked"] = int(row.get("liked", 0)) + liked
        row["skipped_ads"] = int(row.get("skipped_ads", 0)) + skipped_ads
