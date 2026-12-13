"""Warm-up session orchestrator & niche autofill helper."""
from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
import random
import re
import sys
import time
import unicodedata
from typing import Any, Dict, List, Optional, Set

from patchright.async_api import async_playwright

from core.channel_metrics import sync_account_metrics_on_context
from core.human_controller import HumanController, emit_event
from scout.analyzer import _strip_json_response
from scout.crawlers import set_cdp_window_state
from scout.hvideo_bridge import normalize_source_url_key, push_candidate_to_hvideo
from scout.models import ScoutCampaign, ScoutCandidate
from scout.niche_intel import collect_niche_context, suggest_niche_strategy
from .behavior import HumanBehavior, sample_dwell_sec
from .llm_brain import _call_chat_json
from .models import (
    FeedItem,
    LlmBrainConfig,
    PlatformRunStats,
    WarmupIdea,
    WarmupPlan,
    WarmupSessionResult,
)
from .registry import SkillRegistry
from .relevance import WarmupHistoryStore, evaluate_item, normalize_text


def _detect_plan_lang(plan: WarmupPlan) -> str:
    blob = " ".join([plan.name, plan.niche_description, *plan.include_keywords[:12]])
    if _has_vi_diacritics(blob):
        return "vi"
    if re.search(r"\b(vi|vn|viet|tieng viet|vietnam)\b", blob.lower()):
        return "vi"
    return "en"


def _filter_learned_keywords(
    raw_kws: List[str],
    plan: WarmupPlan,
    target_lang: str,
    existing: List[str],
) -> List[str]:
    existing_low = {
        *(k.strip().lower() for k in plan.include_keywords if k),
        *(k.strip().lower() for k in plan.seed_queries if k),
        *(k.strip().lower() for k in existing if k),
    }
    excludes_norm = [normalize_text(x) for x in plan.exclude_keywords if normalize_text(x)]
    accepted: List[str] = []
    for raw in raw_kws:
        kw = str(raw or "").strip().lstrip("#").strip()
        if not (3 <= len(kw) <= 48):
            continue
        if target_lang == "en" and not _is_english_text(kw):
            continue
        norm_kw = normalize_text(kw)
        if not norm_kw or any(ex in norm_kw for ex in excludes_norm):
            continue
        low = kw.lower()
        if low in existing_low:
            continue
        existing_low.add(low)
        accepted.append(kw)
    return accepted


def _maybe_append_idea_bank_md(page_dir: str, plan: WarmupPlan, ideas: List[WarmupIdea]) -> None:
    if not page_dir or not ideas:
        return
    pdir = Path(page_dir)
    if not pdir.is_dir():
        return
    try:
        md_path = pdir / "idea-bank.md"
        stamp = time.strftime("%Y-%m-%d %H:%M")
        lines = [f"\n## [{stamp}] {plan.name} ({len(ideas)} ý tưởng)\n"]
        for idea in ideas:
            kws = ", ".join(idea.new_keywords) if idea.new_keywords else ""
            lines.append(
                f"- **[{idea.platform.upper()} | {idea.score}đ]** {idea.hook}"
                + (f" — _Góc làm lại:_ {idea.angle}" if idea.angle else "")
                + (f" | Tags: `{kws}`" if kws else "")
                + (f" | {idea.source_url}" if idea.source_url else "")
                + "\n"
            )
        with md_path.open("a", encoding="utf-8") as fh:
            fh.writelines(lines)
    except Exception:
        pass


def push_warmup_idea_to_hvideo(
    idea_dict: Dict[str, Any],
    plan_dict: Optional[Dict[str, Any]] = None,
    *,
    target_lang: str = "",
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe: str = r"D:\Hvideo-Portable\Hvideo.exe",
) -> Dict[str, Any]:
    """Convert a captured WarmupIdea into a ScoutCandidate and push to Hvideo AutoPilot."""
    source_url = str(idea_dict.get("source_url") or "").strip()
    if not source_url:
        raise ValueError("Ý tưởng này chưa có URL gốc để đẩy sang Hvideo AutoPilot.")

    pdict = plan_dict if isinstance(plan_dict, dict) else {}
    lang = str(target_lang or "").strip().lower()
    if lang not in ("en", "vi"):
        lang = _detect_plan_lang(WarmupPlan.from_dict(pdict)) if pdict else "en"

    raw_kws = [str(k).strip() for k in (idea_dict.get("new_keywords") or []) if str(k).strip()]
    hashtags: List[str] = []
    for k in raw_kws[:5]:
        cleaned = re.sub(r"[^a-zA-Z0-9_]+", "", k)
        if cleaned:
            hashtags.append(f"#{cleaned}")

    hook = str(idea_dict.get("hook") or idea_dict.get("original_text") or "Warmup Idea").strip()
    angle = str(idea_dict.get("angle") or hook).strip()
    cand = ScoutCandidate(
        id=str(idea_dict.get("id") or f"warmup:{int(time.time())}"),
        platform=str(idea_dict.get("platform") or "tiktok").strip().lower(),
        url=source_url,
        title=hook[:140],
        campaign_id=str(pdict.get("id") or idea_dict.get("plan_id") or "warmup"),
        niche_id=str(pdict.get("niche_preset_id") or ""),
        author=str(idea_dict.get("author") or "").strip(),
        duration_sec=float(idea_dict.get("video_duration_sec") or 0.0),
        viral_score=max(0, min(100, int(idea_dict.get("score") or 80))),
        ai_title_vi=hook[:120],
        ai_hook_vi=angle[:180],
        ai_hashtags=hashtags,
    )
    camp = ScoutCampaign(
        id=str(pdict.get("id") or idea_dict.get("plan_id") or "warmup"),
        name=str(pdict.get("name") or "Warmup Idea"),
        niche_preset_id=str(pdict.get("niche_preset_id") or ""),
        profile_id=str(pdict.get("profile_id") or idea_dict.get("profile_id") or ""),
        target_lang=lang,
        target_publish_platforms=["tiktok", "youtube", "facebook"],
        auto_schedule_publish=True,
        avoid_same_platform_repost=True,
        highlight_mode=(lang == "en"),
    )
    with contextlib.redirect_stdout(sys.stderr):
        proj = push_candidate_to_hvideo(
            cand,
            camp,
            hvideo_url=hvideo_url,
            hvideo_exe_path=hvideo_exe,
            force=True,
        )
    proj_id = proj.get("id") if isinstance(proj, dict) else None
    dedup = bool(proj.get("_deduplicated")) if isinstance(proj, dict) else False
    return {
        "ok": True,
        "project_id": proj_id,
        "deduplicated": dedup,
        "message": (
            f"Đã đẩy ý tưởng sang Hvideo AutoPilot (#{proj_id})."
            if proj_id is not None
            else "Đã gửi ý tưởng sang Hvideo AutoPilot."
        ),
    }


async def _run_single_platform(
    context: Any,
    plan: WarmupPlan,
    platform: str,
    skill: Any,
    history: WarmupHistoryStore,
    budget_sec: float,
    *,
    dry_run: bool,
    minimize_on_open: bool,
    screenshot_dir: Path,
    hvideo_url: str,
    hvideo_exe: str,
    target_lang: str,
    discovered_keywords: List[str],
    captured_ideas: List[WarmupIdea],
) -> PlatformRunStats:
    stats = PlatformRunStats(platform=platform)
    t_start = time.monotonic()
    ctrl = HumanController(platform=f"warmup:{platform}")
    page = await context.new_page()
    await ctrl.attach(page)
    if minimize_on_open:
        try:
            await set_cdp_window_state(context, page, "minimized")
        except Exception:
            pass

    behavior = HumanBehavior(ctrl)
    daily_before = history.get_daily_stats(plan.profile_id, platform)
    daily_likes_used = int(daily_before.get("liked", 0))
    last_like_ts = 0.0
    like_cooldown_sec = random.uniform(20.0, 48.0)

    def _emit_progress(msg: str) -> None:
        emit_event(
            "warmup_progress",
            plan_id=plan.id,
            profile_id=plan.profile_id,
            platform=platform,
            viewed=stats.viewed,
            watched_videos=stats.watched_videos,
            matched=stats.matched,
            liked=stats.liked,
            message=msg,
        )

    try:
        # Decide phases for this platform: mixed (seed -> feed), search_seed, or feed_only.
        queries = list(plan.seed_queries or plan.include_keywords)
        phases: List[tuple[str, float, Optional[str]]] = []
        if plan.browse_mode == "search_seed" and queries:
            phases.append(("search_seed", budget_sec, random.choice(queries)))
        elif plan.browse_mode == "mixed" and queries:
            seed_ratio = random.uniform(0.30, 0.38)
            seed_sec = min(budget_sec * 0.42, max(15.0, budget_sec * seed_ratio))
            feed_sec = max(15.0, budget_sec - seed_sec)
            phases.append(("search_seed", seed_sec, random.choice(queries)))
            phases.append(("feed_only", feed_sec, None))
        else:
            phases.append(("feed_only", budget_sec, None))

        step_idx = 0
        for phase_mode, phase_budget_sec, seed_q in phases:
            if time.monotonic() - t_start >= budget_sec:
                break
            await skill.open_feed(ctrl, behavior, phase_mode, seed_query=seed_q)
            shot_path = screenshot_dir / f"warmup_{plan.profile_id}_{platform}.png"
            blocked_reason = await behavior.ensure_unblocked(shot_path)
            if blocked_reason:
                stats.status = "blocked"
                stats.message = blocked_reason
                emit_event(
                    "warmup_captcha" if "captcha" in blocked_reason.lower() else "warmup_blocked",
                    plan_id=plan.id,
                    profile_id=plan.profile_id,
                    platform=platform,
                    message=blocked_reason,
                    screenshot=str(shot_path) if shot_path.is_file() else "",
                )
                return stats

            phase_start = time.monotonic()
            empty_scrolls = 0
            while (time.monotonic() - phase_start) < phase_budget_sec and (time.monotonic() - t_start) < budget_sec:
                if page.is_closed():
                    break
                blocked_reason = await behavior.ensure_unblocked(shot_path)
                if blocked_reason:
                    stats.status = "blocked"
                    stats.message = blocked_reason
                    emit_event(
                        "warmup_captcha" if "captcha" in blocked_reason.lower() else "warmup_blocked",
                        plan_id=plan.id,
                        profile_id=plan.profile_id,
                        platform=platform,
                        message=blocked_reason,
                        screenshot=str(shot_path) if shot_path.is_file() else "",
                    )
                    return stats

                visible = await skill.extract_visible_items(ctrl)
                progressed = False
                for item, handle in visible:
                    if (time.monotonic() - phase_start) >= phase_budget_sec or (time.monotonic() - t_start) >= budget_sec:
                        break
                    if history.has_seen(plan.profile_id, platform, item.item_id):
                        continue

                    progressed = True
                    step_idx += 1
                    history.mark_seen(plan.profile_id, platform, item.item_id)

                    decision = evaluate_item(
                        item,
                        plan,
                        {"session_viewed": stats.viewed, "session_likes": stats.liked},
                        hvideo_url=hvideo_url,
                        hvideo_exe_path=hvideo_exe,
                    )
                    if decision.source == "local_llm":
                        stats.llm_calls += 1

                    # Self-learn fresh trend keywords & capture standout content ideas.
                    fresh_kws = _filter_learned_keywords(
                        getattr(decision, "new_keywords", []) or [],
                        plan,
                        target_lang,
                        discovered_keywords,
                    )
                    for kw in fresh_kws:
                        if len(discovered_keywords) < 12:
                            discovered_keywords.append(kw)

                    if (
                        (getattr(decision, "idea_worthy", False) and decision.score >= 78)
                        or (decision.score >= 86 and len((item.text or "").strip()) >= 20)
                    ) and len(captured_ideas) < 12:
                        url_key = normalize_source_url_key(item.url) if item.url else ""
                        already_captured = any(
                            (url_key and normalize_source_url_key(existing.source_url) == url_key)
                            or (not url_key and existing.original_text == (item.text or item.alt_text or "")[:360])
                            for existing in captured_ideas
                        )
                        if not already_captured:
                            hook_txt = (
                                getattr(decision, "idea_hook", "")
                                or (item.text or item.alt_text or "")[:120]
                            ).strip()
                            angle_txt = (getattr(decision, "idea_angle", "") or decision.reason).strip()
                            idea = WarmupIdea(
                                id=f"idea-{int(time.time() * 1000)}-{len(captured_ideas) + 1}",
                                plan_id=plan.id,
                                profile_id=plan.profile_id,
                                platform=platform,
                                author=item.author[:80],
                                source_url=item.url,
                                original_text=(item.text or item.alt_text or "")[:360],
                                score=decision.score,
                                hook=hook_txt,
                                angle=angle_txt,
                                new_keywords=fresh_kws[:4],
                                is_video=item.is_video,
                                video_duration_sec=item.video_duration_sec,
                                discovered_at_ms=int(time.time() * 1000),
                                status="new",
                            )
                            captured_ideas.append(idea)
                            emit_event(
                                "warmup_idea",
                                plan_id=plan.id,
                                profile_id=plan.profile_id,
                                platform=platform,
                                action="idea",
                                score=decision.score,
                                message=f"[{platform.upper()} | Ý TƯỞNG {decision.score}đ] {idea.hook[:90]}",
                            )

                    if decision.source == "ad_filter":
                        stats.skipped_ads += 1
                        history.increment_daily(plan.profile_id, platform, skipped_ads=1)
                        emit_event(
                            "warmup_action",
                            plan_id=plan.id,
                            profile_id=plan.profile_id,
                            platform=platform,
                            action="skip_ad",
                            score=0,
                            message=f"Bỏ qua quảng cáo ({item.author or platform})",
                        )
                        continue

                    stats.viewed += 1
                    if decision.relevant:
                        stats.matched += 1

                    if decision.expand_caption or (decision.relevant and random.random() < 0.22):
                        await behavior.maybe_expand_caption(handle)

                    dwell_sec = sample_dwell_sec(decision, item, plan)
                    actual_sec = await behavior.watch_or_read(item, dwell_sec, handle)
                    watched_video_inc = 1 if (item.is_video and decision.relevant and actual_sec >= 5.0) else 0
                    stats.watched_videos += watched_video_inc

                    liked_now = False
                    if (
                        not dry_run
                        and decision.relevant
                        and decision.should_like
                        and not item.already_liked
                        and stats.liked < plan.max_likes_per_platform
                        and (daily_likes_used + stats.liked) < plan.daily_like_cap_per_platform
                        and (time.monotonic() - last_like_ts) >= like_cooldown_sec
                        and random.random() <= plan.like_probability
                    ):
                        try:
                            liked_now = await skill.like_item(ctrl, item, handle)
                        except Exception:
                            liked_now = False
                        if liked_now:
                            stats.liked += 1
                            last_like_ts = time.monotonic()
                            like_cooldown_sec = random.uniform(20.0, 52.0)

                    history.increment_daily(
                        plan.profile_id,
                        platform,
                        viewed=1,
                        watched_videos=watched_video_inc,
                        matched=1 if decision.relevant else 0,
                        liked=1 if liked_now else 0,
                    )

                    action_tag = "like" if liked_now else ("watch" if decision.relevant else "skim")
                    snippet = (item.text or item.alt_text or item.author or item.url)[:72].replace("\n", " ")
                    emit_event(
                        "warmup_action",
                        plan_id=plan.id,
                        profile_id=plan.profile_id,
                        platform=platform,
                        action=action_tag,
                        score=decision.score,
                        source=decision.source,
                        dwell_sec=actual_sec,
                        message=(
                            f"[{platform.upper()} | {action_tag.upper()} | {decision.score}đ · {decision.source}] "
                            f"{actual_sec:.1f}s — {decision.reason} | {snippet}"
                        ),
                    )
                    _emit_progress(f"Đang lướt {platform}: đã xem {stats.viewed}, khớp {stats.matched}, like {stats.liked}")
                    await behavior.maybe_distraction_pause(step_idx)

                    # In mixed seed phase, if hit rate is already healthy after 4+ items, shift early to organic feed.
                    if (
                        phase_mode == "search_seed"
                        and stats.viewed >= 4
                        and (stats.matched / max(1, stats.viewed)) >= 0.40
                        and stats.liked >= 1
                    ):
                        break

                if not progressed:
                    empty_scrolls += 1
                else:
                    empty_scrolls = 0

                max_empty = 3 if phase_mode == "search_seed" else 6
                if empty_scrolls >= max_empty:
                    ctrl.log(f"{platform}: Không thấy bài mới sau {empty_scrolls} lần cuộn — chuyển tiếp.")
                    break

                await skill.advance_feed(ctrl, behavior, phase_mode)

        stats.status = "ok"
        stats.duration_sec = round(time.monotonic() - t_start, 2)
        stats.message = (
            f"Xong {platform}: xem {stats.viewed} bài ({stats.watched_videos} video), "
            f"khớp {stats.matched}, like {stats.liked}."
        )
        return stats
    except Exception as exc:
        stats.status = "failed"
        stats.duration_sec = round(time.monotonic() - t_start, 2)
        stats.message = f"Lỗi khi lướt {platform}: {exc}"
        return stats
    finally:
        history.save()
        await ctrl.close(close_page=(stats.status != "blocked"))


async def run_warmup_plan(
    plan: WarmupPlan,
    cdp_url: str,
    history_path: Path,
    *,
    dry_run: bool = False,
    show_window: bool = False,
    disabled_skills: Optional[Set[str]] = None,
    screenshot_dir: Optional[Path] = None,
    page_dir: str = "",
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe: str = "",
    account_info: Optional[Dict[str, Any]] = None,
) -> WarmupSessionResult:
    """Execute one profile warm-up session across all selected platform skills."""
    t0 = time.monotonic()
    registry = SkillRegistry()
    registry.discover(disabled_skill_ids=disabled_skills)
    history = WarmupHistoryStore(history_path)
    shot_dir = screenshot_dir or (history_path.parent / "screenshots")
    target_lang = _detect_plan_lang(plan)
    discovered_keywords: List[str] = []
    captured_ideas: List[WarmupIdea] = []

    platforms = list(plan.platforms)
    random.shuffle(platforms)
    result = WarmupSessionResult(plan_id=plan.id, profile_id=plan.profile_id, dry_run=dry_run)
    synced_account_info: Optional[Dict[str, Any]] = None
    synced_channels_count = 0

    emit_event(
        "warmup_log",
        plan_id=plan.id,
        profile_id=plan.profile_id,
        platform="warmup",
        message=(
            f"Bắt đầu {'Dry-run ' if dry_run else ''}nuôi Profile '{plan.name}' "
            f"({', '.join(platforms)} | chế độ {plan.browse_mode} | LLM: {plan.llm.provider if plan.llm.enabled else 'tắt'})"
        ),
    )

    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(cdp_url)
        context = browser.contexts[0] if browser.contexts else await browser.new_context()

        for plat_idx, plat in enumerate(platforms):
            skill = registry.get_skill_for_platform(plat, disabled_skill_ids=disabled_skills)
            if skill is None:
                pstat = PlatformRunStats(
                    platform=plat,
                    status="skipped",
                    message=f"Skill cho {plat} đang bị tắt hoặc chưa cài.",
                )
                result.platform_stats.append(pstat)
                emit_event(
                    "warmup_log",
                    plan_id=plan.id,
                    profile_id=plan.profile_id,
                    platform=plat,
                    message=pstat.message,
                )
                continue

            budget_sec = random.uniform(plan.min_duration_min, plan.max_duration_min) * 60.0
            pstat = await _run_single_platform(
                context,
                plan,
                plat,
                skill,
                history,
                budget_sec,
                dry_run=dry_run,
                minimize_on_open=(not show_window) and (plat_idx == 0),
                screenshot_dir=shot_dir,
                hvideo_url=hvideo_url,
                hvideo_exe=hvideo_exe,
                target_lang=target_lang,
                discovered_keywords=discovered_keywords,
                captured_ideas=captured_ideas,
            )
            result.platform_stats.append(pstat)
            result.viewed += pstat.viewed
            result.watched_videos += pstat.watched_videos
            result.matched += pstat.matched
            result.liked += pstat.liked
            result.skipped_ads += pstat.skipped_ads
            result.llm_calls += pstat.llm_calls
            if pstat.status == "blocked":
                result.blocked_platforms.append(plat)

        has_channels = isinstance(account_info, dict) and bool(account_info.get("channels") or [])
        all_blocked = bool(result.blocked_platforms) and result.viewed == 0
        if not dry_run and has_channels and not all_blocked:
            emit_event(
                "warmup_log",
                plan_id=plan.id,
                profile_id=plan.profile_id,
                platform="channels",
                action="sync_metrics",
                message="Đang quét ké số liệu các kênh gắn kèm vào Hồ sơ Kênh...",
            )
            try:
                sync_res = await sync_account_metrics_on_context(context, account_info or {}, quick=True)
                if int(sync_res.get("updated_count") or 0) > 0 and isinstance(sync_res.get("account_info"), dict):
                    synced_account_info = sync_res["account_info"]
                    synced_channels_count = int(sync_res["updated_count"])
                    emit_event(
                        "warmup_log",
                        plan_id=plan.id,
                        profile_id=plan.profile_id,
                        platform="channels",
                        action="sync_metrics",
                        message=f"Đã quét xong {synced_channels_count} kênh để cập nhật Hồ sơ Kênh.",
                    )
            except Exception as exc:
                emit_event(
                    "warmup_log",
                    plan_id=plan.id,
                    profile_id=plan.profile_id,
                    platform="channels",
                    action="sync_metrics",
                    message=f"Quét ké số liệu kênh gặp lỗi nhẹ (bỏ qua): {exc}",
                )

    result.discovered_keywords = discovered_keywords
    result.captured_ideas = captured_ideas
    _maybe_append_idea_bank_md(page_dir, plan, captured_ideas)

    result.duration_sec = round(time.monotonic() - t0, 2)
    if result.blocked_platforms and result.viewed == 0:
        result.status = "blocked"
    elif result.blocked_platforms or any(p.status == "failed" for p in result.platform_stats):
        result.status = "partial"
    else:
        result.status = "ok"

    extra_notes: List[str] = []
    if captured_ideas:
        extra_notes.append(f"lưu {len(captured_ideas)} ý tưởng")
    if discovered_keywords:
        extra_notes.append(f"+{len(discovered_keywords)} từ khóa trend")
    if synced_channels_count > 0:
        extra_notes.append(f"cập nhật {synced_channels_count} kênh")
    extra_str = f", {', '.join(extra_notes)}" if extra_notes else ""
    result.message = (
        f"Hoàn tất '{plan.name}': xem {result.viewed} bài ({result.watched_videos} video), "
        f"khớp {result.matched}, like {result.liked}, gọi LLM {result.llm_calls} lần{extra_str}."
    )
    summary_payload = result.to_dict()
    if synced_account_info is not None and synced_channels_count > 0:
        summary_payload["synced_account_info"] = synced_account_info
        summary_payload["synced_channels_count"] = synced_channels_count
    emit_event("warmup_summary", **summary_payload)
    return result


def _has_vi_diacritics(text: str) -> bool:
    if not text:
        return False
    if "đ" in text.lower():
        return True
    nfd = unicodedata.normalize("NFD", text)
    return any(unicodedata.category(ch) == "Mn" for ch in nfd)


def _is_english_text(text: str) -> bool:
    if not text or _has_vi_diacritics(text):
        return False
    # Exclude CJK characters when filtering EN keywords from mixed Scout campaigns.
    return not bool(re.search(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", text))


def _resolve_niche_language_and_keywords(
    scout_state_path: str,
    niche_name: str,
    profile_name: str,
    seed: str,
) -> tuple[str, List[str]]:
    """Detect target_lang ('en' | 'vi') and known keywords from scout.json or profile/niche text."""
    probe_blob = f"{niche_name} {profile_name} {seed}".lower()
    if scout_state_path and Path(scout_state_path).is_file():
        try:
            sdata = json.loads(Path(scout_state_path).read_text(encoding="utf-8"))
            campaigns = sdata.get("campaigns") if isinstance(sdata, dict) else None
            if isinstance(campaigns, list):
                best_camp: Optional[Dict[str, Any]] = None
                best_score = 0
                seed_tokens = {t for t in re.split(r"[^a-z0-9]+", probe_blob) if len(t) >= 2}
                for camp in campaigns:
                    if not isinstance(camp, dict):
                        continue
                    cname = str(camp.get("name") or "").lower()
                    ctokens = {t for t in re.split(r"[^a-z0-9]+", cname) if len(t) >= 2}
                    overlap = len(seed_tokens & ctokens)
                    if seed.lower() and seed.lower() in cname:
                        overlap += 5
                    if overlap > best_score:
                        best_score = overlap
                        best_camp = camp
                if best_camp and best_score >= 2:
                    tlang = str(best_camp.get("target_lang") or "").strip().lower()
                    kws = [str(k).strip() for k in (best_camp.get("keywords") or []) if str(k).strip()]
                    if tlang in ("en", "vi"):
                        return tlang, kws
        except Exception:
            pass

    if _has_vi_diacritics(niche_name) or _has_vi_diacritics(profile_name):
        return "vi", []
    if re.search(r"\b(vi|vn|viet|tieng viet|vietnam)\b", probe_blob):
        return "vi", []
    return "en", []


def autofill_warmup_niche(
    *,
    niche_name: str = "",
    profile_name: str = "",
    outbox_dir: str = "",
    page_dir: str = "",
    history_path: str = "",
    scout_state_path: str = "",
    llm_cfg: Optional[LlmBrainConfig] = None,
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe_path: str = "",
) -> Dict[str, Any]:
    """Generate include/exclude keywords, seed queries & niche description from history + Local LLM or Hvideo AI."""
    ctx = collect_niche_context(
        niche_name=niche_name,
        profile_name=profile_name,
        outbox_dir=outbox_dir,
        page_dir=page_dir,
        history_path=history_path,
        scout_state_path=scout_state_path,
    )
    seed = str(ctx.get("seed") or niche_name or profile_name or "trending shorts").strip()
    target_lang, scout_kws = _resolve_niche_language_and_keywords(
        scout_state_path,
        niche_name,
        profile_name,
        seed,
    )
    is_en = target_lang == "en"
    if is_en:
        filtered_scout_kws = [k for k in scout_kws if _is_english_text(k)]
        default_excludes = ["sponsored", "promoted", "shop now", "buy now", "giveaway", "crypto", "casino"]
    else:
        filtered_scout_kws = scout_kws
        default_excludes = ["quảng cáo", "bán hàng", "shopee", "lazada", "livestream bán"]

    # Try Local LLM first if enabled & reachable, else fall back to Hvideo's suggest_niche_strategy.
    if llm_cfg and llm_cfg.enabled and llm_cfg.provider != "hvideo_shared":
        lang_rule = (
            "Target Language: US English ONLY. Every field (niche_description, include_keywords, exclude_keywords, seed_queries) MUST be 100% English. Zero Vietnamese.\n"
            if is_en
            else "Target Language: Vietnamese (and relevant English/local tags if natural). Write niche_description and keywords in Vietnamese.\n"
        )
        prompt = (
            "You configure a social media account warm-up persona (Facebook, Instagram, TikTok, Threads).\n"
            f"Profile Name: {profile_name or seed}\n"
            f"Niche Seed: {seed}\n"
            f"Known Niche Keywords: {', '.join(filtered_scout_kws[:10]) or seed}\n"
            f"{lang_rule}\n"
            "Return ONLY valid JSON with keys:\n"
            '- "niche_description": concise 1-2 sentence persona summary\n'
            '- "include_keywords": array of 10-14 high-signal keywords/hashtags/topics\n'
            '- "exclude_keywords": array of 5-8 off-topic/spam terms to avoid\n'
            '- "seed_queries": array of 4-6 short search queries to train feed algorithm'
        )
        try:
            autofill_cfg = LlmBrainConfig(
                enabled=llm_cfg.enabled,
                provider=llm_cfg.provider,
                base_url=llm_cfg.base_url,
                model=llm_cfg.model,
                api_key=llm_cfg.api_key,
                timeout_sec=max(llm_cfg.timeout_sec, 60.0),
                decision_mode=llm_cfg.decision_mode,
            )
            raw = _call_chat_json(
                autofill_cfg,
                prompt,
                max_tokens=700,
                hvideo_url=hvideo_url,
                hvideo_exe_path=hvideo_exe_path,
            )
            parsed = json.loads(_strip_json_response(raw))
            if isinstance(parsed, dict) and parsed.get("include_keywords"):
                inc = [str(x).strip() for x in (parsed.get("include_keywords") or []) if str(x).strip()]
                exc = [str(x).strip() for x in (parsed.get("exclude_keywords") or []) if str(x).strip()]
                seeds = [str(x).strip() for x in (parsed.get("seed_queries") or []) if str(x).strip()]
                if is_en:
                    inc = [x for x in inc if _is_english_text(x)]
                    exc = [x for x in exc if _is_english_text(x)]
                    seeds = [x for x in seeds if _is_english_text(x)]
                desc_fallback = f"US English fan account focused on {seed}." if is_en else f"Tài khoản chuyên chủ đề {seed}."
                return {
                    "niche_description": str(parsed.get("niche_description") or desc_fallback).strip(),
                    "include_keywords": list(dict.fromkeys([*filtered_scout_kws, *inc]))[:16] or [seed],
                    "exclude_keywords": (exc or default_excludes)[:10],
                    "seed_queries": (seeds or inc or [seed])[:8],
                    "source": f"local_llm:{llm_cfg.provider}",
                }
        except Exception:
            pass

    with contextlib.redirect_stdout(sys.stderr):
        strat = suggest_niche_strategy(
            campaign=ScoutCampaign(
                id="warmup-autofill",
                name=seed,
                platforms=["tiktok", "youtube", "facebook"],
                target_lang=target_lang,
            ),
            niche_name=seed,
            profile_name=profile_name,
            outbox_dir=outbox_dir,
            page_dir=page_dir,
            history_path=history_path,
            scout_state_path=scout_state_path,
            hvideo_url=hvideo_url,
            hvideo_exe_path=hvideo_exe_path,
        )
    kws = [str(k).strip() for k in (strat.get("keywords") or []) if str(k).strip()]
    tags = [str(t).strip() for t in (ctx.get("posted_hashtags") or []) if str(t).strip()]
    merged_inc = list(dict.fromkeys([seed, *filtered_scout_kws, *kws, *tags]))
    if is_en:
        merged_inc = [k for k in merged_inc if _is_english_text(k)]
    merged_inc = merged_inc[:14] or [seed]
    desc = str(strat.get("summary") or "").strip()
    if is_en and (not desc or _has_vi_diacritics(desc)):
        desc = f"US English social persona focused on {seed}."
    elif not desc:
        desc = f"Nội dung xoay quanh {seed}."
    return {
        "niche_description": desc,
        "include_keywords": merged_inc,
        "exclude_keywords": default_excludes,
        "seed_queries": merged_inc[:5],
        "source": "hvideo_niche_intel",
    }
