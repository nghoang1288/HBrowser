"""CLI entrypoint for the Hybrid Patchright + HBrowser Motion Publisher Engine."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import json
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Coroutine, Dict, Optional

# Ensure local imports work regardless of working directory.
ENGINE_DIR = Path(__file__).resolve().parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from patchright.async_api import async_playwright

from core.channel_metrics import sync_profile_metrics_over_cdp
from core.human_controller import HumanController, SecurityGateError, emit_event
from core.outbox import load_manifest, scan_outbox
from core.shard_api import ShardLocalClient
from platforms.common import PublishResult, STUDIO_URLS, build_shot_path, record_post_log
from platforms.facebook import inspect_facebook, publish_facebook
from platforms.instagram import inspect_instagram, publish_instagram
from platforms.threads import inspect_threads, publish_threads
from platforms.tiktok import inspect_tiktok, publish_tiktok
from platforms.youtube import inspect_youtube, publish_youtube
from platforms.x import publish_x
from scout import (
    CDP_REQUIRED_PLATFORMS,
    ScoutCampaign,
    ScoutCandidate,
    analyze_with_llm,
    crawl_campaign,
    push_candidate_to_hvideo,
    set_cdp_window_state,
    suggest_niche_strategy,
)
from warmup import (
    LlmBrainConfig,
    SkillRegistry,
    WarmupPlan,
    autofill_warmup_niche,
    push_warmup_idea_to_hvideo,
    run_warmup_plan,
    stop_bonsai_server,
    test_local_llm,
)

PLATFORM_RUNNERS: Dict[
    str, Callable[[Any, Dict[str, Any], str, str | None, Path], Coroutine[Any, Any, PublishResult]]
] = {
    "tiktok": publish_tiktok,
    "youtube": publish_youtube,
    "facebook": publish_facebook,
    "instagram": publish_instagram,
    "threads": publish_threads,
    "x": publish_x,
}

PLATFORM_LABELS: Dict[str, tuple[str, str]] = {
    "tiktok": ("TikTok", "tk"),
    "youtube": ("YouTube Shorts", "yt"),
    "facebook": ("Facebook Reels", "fb"),
    "instagram": ("Instagram Reels", "ig"),
    "threads": ("Threads", "th"),
    "x": ("X", "x"),
}


def _resolve_cdp(args: argparse.Namespace) -> tuple[str, Optional[ShardLocalClient], Optional[str]]:
    if getattr(args, "cdp_url", None):
        return args.cdp_url, None, None
    profile = getattr(args, "profile", None)
    if not profile:
        raise RuntimeError("Cần truyền --cdp-url hoặc --profile.")
    client = ShardLocalClient(api_url=getattr(args, "api_url", None))
    restart = bool(getattr(args, "restart_if_no_cdp", False))
    # Default to True when invoked by headless UI if flag isn't exposed, or honor explicit flag.
    prof, ws = client.ensure_cdp(profile, restart_if_no_cdp=restart, headless=bool(getattr(args, "headless", False)))
    return ws, client, prof["id"]


def _apply_cli_overrides(manifest: Dict[str, Any], args: argparse.Namespace) -> Dict[str, Any]:
    out = dict(manifest)
    if getattr(args, "sound", None):
        out["tiktok_sound"] = args.sound.strip()
    if getattr(args, "sound_match", None):
        out["tiktok_sound_match"] = args.sound_match.strip()
    if getattr(args, "sound_db", None) is not None:
        out["tiktok_sound_db"] = float(args.sound_db)
    if getattr(args, "channel_id", None):
        out["youtube_channel_id"] = args.channel_id.strip()
    if getattr(args, "visibility", None):
        out["youtube_visibility"] = args.visibility.strip().lower()
    if getattr(args, "fb_page_id", None):
        out["facebook_page_id"] = args.fb_page_id.strip()
    if getattr(args, "fb_page_name", None):
        out["facebook_page_name"] = args.fb_page_name.strip()
    if getattr(args, "ig_handle", None):
        out["instagram_handle"] = args.ig_handle.strip().lstrip("@")
    if getattr(args, "threads_handle", None):
        out["threads_handle"] = args.threads_handle.strip().lstrip("@")
    if getattr(args, "hook", None):
        out["hook_text"] = args.hook.strip()
    if getattr(args, "credit", None):
        out["credit"] = args.credit.strip()
    if getattr(args, "page_dir", None):
        out["page_dir"] = args.page_dir.strip()
    return out


def _maybe_record_log(
    platform: str,
    manifest: Dict[str, Any],
    res: PublishResult,
    page_dir: Optional[str],
) -> None:
    if res.status not in ("draft_saved", "scheduled", "published"):
        return
    target_dir = page_dir or manifest.get("page_dir") or ""
    if not target_dir:
        return
    video_p = Path(manifest.get("video_path") or "video.mp4")
    plat_label, prefix = PLATFORM_LABELS.get(platform, (platform.title(), platform[:2]))
    sched_dt: Optional[datetime] = None
    if res.scheduled_at:
        try:
            sched_dt = datetime.strptime(res.scheduled_at[:16], "%Y-%m-%d %H:%M")
        except ValueError:
            sched_dt = None
    summary = manifest.get("title") or manifest.get("full_caption") or ""
    record_post_log(
        target_dir,
        plat_label,
        prefix,
        video_p,
        summary,
        res.status,
        schedule_dt=sched_dt,
        hook=manifest.get("hook_text", ""),
        credit=manifest.get("credit", ""),
    )


async def _inspect_generic_studio(context: Any, platform: str, screenshot_dir: Path) -> Dict[str, Any]:
    url = STUDIO_URLS[platform]
    ctrl = HumanController(platform)
    shot_path = build_shot_path(screenshot_dir, "inspect", platform)
    page = await context.new_page()
    await page.bring_to_front()
    await ctrl.attach(page)
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(3.0)
        blocked = await ctrl.check_security_gate(shot_path)
        if not blocked:
            shot_path.parent.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(shot_path), full_page=False)
        return {
            "platform": platform,
            "blocked": bool(blocked),
            "message": blocked or f"{platform.title()} Studio đã sẵn sàng.",
            "url": page.url,
            "title": await page.title(),
            "channel_id": "",
            "shorts_count": None,
            "screenshot": str(shot_path),
        }
    finally:
        await ctrl.close()


async def _cmd_open_studio(cdp_url: str, platform: str) -> int:
    url = STUDIO_URLS.get(platform.lower())
    if not url:
        raise ValueError(f"Nền tảng không hợp lệ: {platform}")
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(cdp_url)
        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = await context.new_page()
        await page.bring_to_front()
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        emit_event("result", platform=platform, status="opened", message=f"Đã mở {url}")
    return 0


async def _cmd_inspect(args: argparse.Namespace) -> int:
    platform = args.platform.lower().strip()
    cdp_url, _, _ = _resolve_cdp(args)
    screenshot_dir = Path(args.screenshot_dir or (ENGINE_DIR.parent / "portable-data" / "publisher" / "screenshots"))
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(cdp_url)
        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        if platform == "tiktok":
            info = await inspect_tiktok(context, screenshot_dir)
        elif platform == "youtube":
            info = await inspect_youtube(context, screenshot_dir, channel_id=getattr(args, "channel_id", None))
        elif platform == "facebook":
            info = await inspect_facebook(
                context,
                screenshot_dir,
                page_id=getattr(args, "fb_page_id", None) or getattr(args, "channel_id", None),
                page_name=getattr(args, "fb_page_name", None),
            )
        elif platform == "instagram":
            info = await inspect_instagram(
                context,
                screenshot_dir,
                page_id=getattr(args, "fb_page_id", None) or getattr(args, "channel_id", None),
                ig_handle=getattr(args, "ig_handle", None),
            )
        elif platform == "threads":
            info = await inspect_threads(
                context,
                screenshot_dir,
                handle=getattr(args, "threads_handle", None) or getattr(args, "channel_id", None),
            )
        else:
            info = await _inspect_generic_studio(context, platform, screenshot_dir)
    emit_event("inspect", **info)
    return 2 if info.get("blocked") else 0


async def _cmd_run(args: argparse.Namespace) -> int:
    platform = args.platform.lower().strip()
    runner = PLATFORM_RUNNERS.get(platform)
    if not runner:
        emit_event("result", platform=platform, status="failed", message=f"Nền tảng '{platform}' chưa được hỗ trợ.")
        return 1

    cdp_url, client, profile_id = _resolve_cdp(args)
    manifest = _apply_cli_overrides(load_manifest(args.manifest), args)
    schedule_str = args.schedule if args.schedule is not None else manifest.get("scheduled_at") or None
    if getattr(args, "publish_now", False):
        schedule_str = None
    screenshot_dir = Path(args.screenshot_dir or (ENGINE_DIR.parent / "portable-data" / "publisher" / "screenshots"))

    emit_event("log", platform=platform, message=f"Kết nối Patchright CDP -> {platform} ({args.mode})")

    code = 0
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(cdp_url)
        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        try:
            res = await runner(context, manifest, args.mode, schedule_str, screenshot_dir)
            _maybe_record_log(platform, manifest, res, getattr(args, "page_dir", None))
            emit_event("result", **res.to_dict())
            code = 0
        except SecurityGateError as gate:
            emit_event(
                "result",
                platform=platform,
                status="blocked",
                mode=args.mode,
                message=gate.reason,
                screenshot=gate.screenshot_path or "",
            )
            code = 2
        except Exception as exc:
            tb_lines = [ln.strip() for ln in traceback.format_exc().strip().splitlines()[-4:]]
            emit_event("log", platform=platform, message="Traceback: " + " | ".join(tb_lines))
            emit_event(
                "result",
                platform=platform,
                status="failed",
                mode=args.mode,
                message=str(exc),
                screenshot="",
            )
            code = 1

    if getattr(args, "stop_after", False) and code == 0 and client and profile_id:
        client.stop_profile(profile_id)
    return code


def _load_seen_ids(seen_file: Optional[str]) -> set[str]:
    if not seen_file:
        return set()
    p = Path(seen_file)
    if not p.is_file():
        return set()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {str(x).strip() for x in data if str(x).strip()}
    except Exception:
        pass
    return set()


def _push_candidates_batch(
    candidates: list[ScoutCandidate],
    campaign: ScoutCampaign,
    hvideo_url: str,
    hvideo_exe: str,
    *,
    err_prefix: str = "Lỗi đẩy Hvideo",
) -> tuple[int, list[str]]:
    pushed_count = 0
    new_seen_ids: list[str] = []
    for cand in candidates:
        try:
            proj = push_candidate_to_hvideo(
                cand,
                campaign,
                hvideo_url=hvideo_url,
                hvideo_exe_path=hvideo_exe,
            )
            proj_id = proj.get("id")
            cand.hvideo_project_id = int(proj_id) if proj_id is not None else None
            if proj.get("_deduplicated"):
                existing_st = str(proj.get("status") or "").strip().lower()
                if existing_st == "published":
                    cand.status = "ready_outbox"
                elif existing_st == "paused":
                    cand.status = "paused"
                else:
                    cand.status = "rendering"
                new_seen_ids.append(cand.id)
                emit_event(
                    "scout_log",
                    platform="hvideo",
                    campaign_id=campaign.id,
                    candidate_id=cand.id,
                    project_id=cand.hvideo_project_id,
                    message=(
                        f"Bỏ qua đẩy trùng '{cand.ai_title_vi or cand.title}' — "
                        f"đã có Hvideo Project #{cand.hvideo_project_id} ({existing_st or 'active'})."
                    ),
                )
            else:
                cand.status = "queued_hvideo"
                pushed_count += 1
                new_seen_ids.append(cand.id)
                emit_event(
                    "scout_pushed",
                    campaign_id=campaign.id,
                    candidate_id=cand.id,
                    project_id=cand.hvideo_project_id,
                    message=f"Đã đẩy '{cand.ai_title_vi or cand.title}' -> Hvideo Project #{cand.hvideo_project_id}",
                )
        except Exception as exc:
            cand.status = "failed"
            emit_event(
                "scout_log",
                platform=cand.platform,
                message=f"{err_prefix} ('{cand.title[:40]}'): {exc}",
            )
    return pushed_count, new_seen_ids


def _merge_unique(base: list[str], extra: list[str], limit: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for val in [*base, *extra]:
        s = str(val or "").strip()
        low = s.lower()
        if s and low not in seen:
            seen.add(low)
            out.append(s)
        if len(out) >= limit:
            break
    return out


async def _cmd_scout_run(args: argparse.Namespace) -> int:
    camp_raw = json.loads(Path(args.campaign_file).read_text(encoding="utf-8"))
    campaign = ScoutCampaign.from_dict(camp_raw)
    seen_ids = _load_seen_ids(getattr(args, "seen_file", None))

    ai_strategy: dict[str, Any] | None = None
    discovered_keywords: list[str] = []
    discovered_channels: list[str] = []

    need_ai_discovery = (
        (not campaign.keywords and not campaign.channel_urls)
        or (campaign.auto_ai_keywords and len(campaign.keywords) < 3)
    )
    if need_ai_discovery:
        emit_event(
            "scout_log",
            platform="ai",
            campaign_id=campaign.id,
            message=f"[Bước 1/4] AI đang phân tích xu hướng & mở rộng từ khóa cho '{campaign.name}'...",
        )
        try:
            ai_strategy = suggest_niche_strategy(
                campaign=campaign,
                niche_name=getattr(args, "niche_name", "") or "",
                profile_name=getattr(args, "profile_name", "") or "",
                outbox_dir=getattr(args, "outbox_dir", "") or "",
                page_dir=getattr(args, "page_dir", "") or "",
                history_path=getattr(args, "history_file", "") or "",
                scout_state_path=getattr(args, "scout_file", "") or "",
                hvideo_url=args.hvideo_url,
                hvideo_exe_path=args.hvideo_exe,
            )
            discovered_keywords = list(ai_strategy.get("keywords") or [])
            discovered_channels = list(ai_strategy.get("competitor_channels") or [])
            campaign.keywords = _merge_unique(campaign.keywords, discovered_keywords, limit=6)
            campaign.channel_urls = _merge_unique(campaign.channel_urls, discovered_channels, limit=6)
            emit_event(
                "scout_log",
                platform="ai",
                campaign_id=campaign.id,
                message=(
                    f"AI tự tìm được {len(discovered_keywords)} từ khóa & "
                    f"{len(discovered_channels)} kênh đối thủ cho '{ai_strategy.get('normalized_niche') or campaign.name}'."
                ),
            )
        except Exception as exc:
            emit_event("scout_log", platform="ai", campaign_id=campaign.id, message=f"Cảnh báo AI research từ khóa: {exc}")

    cdp_url: Optional[str] = getattr(args, "cdp_url", None)
    needs_cdp = any(p in CDP_REQUIRED_PLATFORMS for p in campaign.platforms)
    if not cdp_url and needs_cdp and getattr(args, "profile", None):
        try:
            cdp_url, _, _ = _resolve_cdp(args)
        except Exception as exc:
            emit_event("scout_log", platform="cdp", campaign_id=campaign.id, message=f"Cảnh báo CDP ({exc}) — vẫn tiếp tục quét các nền tảng không cần CDP.")
            cdp_url = None

    emit_event("scout_log", platform="scout", campaign_id=campaign.id, message=f"[Bước 2/4] Bắt đầu quét '{campaign.name}' ({len(campaign.keywords)} từ khóa, {len(campaign.channel_urls)} kênh)...")
    candidates = await crawl_campaign(campaign, cdp_url=cdp_url, minimize_window=not getattr(args, "show_window", False))
    emit_event("scout_log", platform="ai", campaign_id=campaign.id, message=f"[Bước 3/4] AI đang chấm điểm Viral & viết Hook cho {len(candidates)} video...")
    candidates = analyze_with_llm(
        candidates,
        campaign,
        hvideo_url=args.hvideo_url,
        hvideo_exe_path=args.hvideo_exe,
    )

    # Learn new competitor channels from high-scoring discovered videos
    for cand in candidates:
        if cand.viral_score >= campaign.min_viral_score and cand.author_url.startswith("http"):
            if cand.author_url not in discovered_channels:
                discovered_channels.append(cand.author_url)
        emit_event("scout_candidate", campaign_id=campaign.id, candidate=cand.to_dict())

    pushed_count = 0
    new_seen_ids: list[str] = []
    if campaign.auto_push_hvideo and not getattr(args, "dry_run", False):
        eligible = [
            c
            for c in candidates
            if c.id not in seen_ids and c.viral_score >= campaign.min_viral_score and c.ai_verdict != "skip"
        ][: campaign.max_per_run]
        if eligible:
            emit_event(
                "scout_log",
                platform="hvideo",
                campaign_id=campaign.id,
                message=f"[Bước 4/4] Đang đẩy {len(eligible)} video đạt chuẩn sang Hvideo AutoPilot...",
            )
        pushed_count, new_seen_ids = _push_candidates_batch(
            eligible,
            campaign,
            args.hvideo_url,
            args.hvideo_exe,
            err_prefix="Lỗi đẩy sang Hvideo",
        )

    emit_event(
        "scout_summary",
        campaign_id=campaign.id,
        candidates=[c.to_dict() for c in candidates],
        pushed_count=pushed_count,
        new_seen_ids=new_seen_ids,
        discovered_keywords=discovered_keywords,
        discovered_channels=discovered_channels[:15],
        ai_strategy=ai_strategy,
        message=f"Hoàn tất quét '{campaign.name}': tìm thấy {len(candidates)} video, đã đẩy {pushed_count} video sang Hvideo.",
    )
    return 0


def _cmd_scout_suggest(args: argparse.Namespace) -> int:
    camp_raw = json.loads(Path(args.campaign_file).read_text(encoding="utf-8"))
    campaign = ScoutCampaign.from_dict(camp_raw)
    strategy = suggest_niche_strategy(
        campaign=campaign,
        niche_name=getattr(args, "niche_name", "") or "",
        profile_name=getattr(args, "profile_name", "") or "",
        outbox_dir=getattr(args, "outbox_dir", "") or "",
        page_dir=getattr(args, "page_dir", "") or "",
        history_path=getattr(args, "history_file", "") or "",
        scout_state_path=getattr(args, "scout_file", "") or "",
        hvideo_url=args.hvideo_url,
        hvideo_exe_path=args.hvideo_exe,
    )
    emit_event("scout_strategy", campaign_id=campaign.id, **strategy)
    return 0


async def _cmd_window_state(args: argparse.Namespace) -> int:
    ws, _, _ = _resolve_cdp(args)
    state = str(getattr(args, "state", "normal") or "normal").strip().lower()
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(ws)
        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        pages = [p for p in context.pages if not p.is_closed()]
        temp_page = False
        if pages:
            page = pages[-1]
        else:
            page = await context.new_page()
            temp_page = True
        ok = await set_cdp_window_state(context, page, state)
        if temp_page:
            try:
                await page.close()
            except Exception:
                pass
    print(json.dumps({"ok": ok, "state": state}))
    return 0 if ok else 1


def _cmd_scout_push(args: argparse.Namespace) -> int:
    camp_raw = json.loads(Path(args.campaign_file).read_text(encoding="utf-8"))
    campaign = ScoutCampaign.from_dict(camp_raw)
    cand_rows = json.loads(Path(args.candidates_file).read_text(encoding="utf-8"))
    candidates = [ScoutCandidate.from_dict(r) for r in cand_rows if isinstance(r, dict)]

    pushed_count, new_seen_ids = _push_candidates_batch(
        candidates,
        campaign,
        args.hvideo_url,
        args.hvideo_exe,
    )

    emit_event(
        "scout_summary",
        campaign_id=campaign.id,
        candidates=[c.to_dict() for c in candidates],
        pushed_count=pushed_count,
        new_seen_ids=new_seen_ids,
        message=f"Đã đẩy {pushed_count}/{len(candidates)} video sang Hvideo AutoPilot.",
    )
    return 0


async def _cmd_warmup_run(args: argparse.Namespace) -> int:
    plan_raw = json.loads(Path(args.plan_file).read_text(encoding="utf-8"))
    plan = WarmupPlan.from_dict(plan_raw)
    cdp_url, _, _ = _resolve_cdp(args)
    history_path = Path(
        args.history_file
        or (ENGINE_DIR.parent / "portable-data" / "publisher" / "warmup_history.json")
    )
    screenshot_dir = Path(
        args.screenshot_dir
        or (ENGINE_DIR.parent / "portable-data" / "publisher" / "screenshots")
    )
    disabled = {
        s.strip()
        for s in str(getattr(args, "disabled_skills", "") or "").split(",")
        if s.strip()
    }
    account_info = None
    if getattr(args, "account_file", None) and Path(args.account_file).is_file():
        account_info = json.loads(Path(args.account_file).read_text(encoding="utf-8"))
    res = await run_warmup_plan(
        plan,
        cdp_url,
        history_path,
        dry_run=bool(getattr(args, "dry_run", False)),
        show_window=bool(getattr(args, "show_window", False)),
        disabled_skills=disabled,
        screenshot_dir=screenshot_dir,
        page_dir=str(getattr(args, "page_dir", "") or ""),
        hvideo_url=args.hvideo_url,
        hvideo_exe=args.hvideo_exe,
        account_info=account_info,
    )
    return 2 if res.status == "blocked" else 0


async def _cmd_channel_metrics_sync(args: argparse.Namespace) -> int:
    account_info = json.loads(Path(args.account_file).read_text(encoding="utf-8"))
    res = await sync_profile_metrics_over_cdp(
        args.cdp_url,
        account_info,
        quick=bool(getattr(args, "quick", False)),
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0


def _cmd_warmup_autofill(args: argparse.Namespace) -> int:
    llm_cfg = None
    if getattr(args, "llm_file", None) and Path(args.llm_file).is_file():
        llm_cfg = LlmBrainConfig.from_dict(json.loads(Path(args.llm_file).read_text(encoding="utf-8")))
    out = autofill_warmup_niche(
        niche_name=getattr(args, "niche_name", "") or "",
        profile_name=getattr(args, "profile_name", "") or "",
        outbox_dir=getattr(args, "outbox_dir", "") or "",
        page_dir=getattr(args, "page_dir", "") or "",
        history_path=getattr(args, "history_file", "") or "",
        scout_state_path=getattr(args, "scout_file", "") or "",
        llm_cfg=llm_cfg,
        hvideo_url=args.hvideo_url,
        hvideo_exe_path=args.hvideo_exe,
    )
    print(json.dumps(out, ensure_ascii=False))
    return 0


def _cmd_warmup_skills(args: argparse.Namespace) -> int:
    disabled = {
        s.strip()
        for s in str(getattr(args, "disabled_skills", "") or "").split(",")
        if s.strip()
    }
    manifests = [m.to_dict() for m in SkillRegistry().list_manifests(disabled_skill_ids=disabled)]
    print(json.dumps(manifests, ensure_ascii=False))
    return 0


def _cmd_warmup_llm_test(args: argparse.Namespace) -> int:
    raw = json.loads(Path(args.llm_file).read_text(encoding="utf-8"))
    cfg = LlmBrainConfig.from_dict(raw)
    res = test_local_llm(
        cfg,
        hvideo_url=args.hvideo_url,
        hvideo_exe_path=args.hvideo_exe,
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


def _cmd_warmup_llm_stop(_args: argparse.Namespace) -> int:
    res = stop_bonsai_server()
    print(json.dumps(res, ensure_ascii=False))
    return 0


def _cmd_warmup_idea_push(args: argparse.Namespace) -> int:
    idea_raw = json.loads(Path(args.idea_file).read_text(encoding="utf-8"))
    plan_raw: Dict[str, Any] = {}
    if getattr(args, "plan_file", None) and Path(args.plan_file).is_file():
        plan_raw = json.loads(Path(args.plan_file).read_text(encoding="utf-8"))
    res = push_warmup_idea_to_hvideo(
        idea_raw,
        plan_raw,
        target_lang=str(getattr(args, "target_lang", "") or ""),
        hvideo_url=args.hvideo_url,
        hvideo_exe=args.hvideo_exe,
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0


def _normalize_queue_item(item: Dict[str, Any]) -> Dict[str, Any]:
    if item.get("manifest"):
        manifest = load_manifest(item["manifest"])
    else:
        video_p = str(Path(item["video"]).resolve())
        title = (item.get("title") or "").strip()
        desc = (item.get("description") or "").strip()
        caption = (item.get("caption") or item.get("full_caption") or "").strip()
        if not caption:
            caption = "\n\n".join(x for x in (title, desc) if x).strip()
        stem = Path(item["video"]).stem
        manifest = {
            "folder_name": item.get("folder_name") or stem,
            "project_dir": str(Path(video_p).parent),
            "title": title,
            "description": desc,
            "full_caption": caption,
            "hook_text": (item.get("hook") or item.get("hook_text") or "").strip(),
            "credit": (item.get("credit") or "").strip(),
            "video_path": video_p,
            "thumbnail_path": item.get("thumbnail") or item.get("thumbnail_path") or "",
            "tiktok_sound": (item.get("sound") or item.get("tiktok_sound") or "").strip(),
            "tiktok_sound_match": (item.get("sound_match") or item.get("tiktok_sound_match") or "").strip(),
            "tiktok_sound_db": float(item.get("sound_db", item.get("tiktok_sound_db", -18.0))),
            "youtube_visibility": (item.get("visibility") or item.get("youtube_visibility") or "public").lower(),
            "youtube_channel_id": (item.get("channel_id") or item.get("youtube_channel_id") or "").strip(),
            "facebook_page_id": str(item.get("page_id") or item.get("facebook_page_id") or "").strip(),
            "facebook_page_name": (item.get("page_name") or item.get("facebook_page_name") or "").strip(),
            "instagram_handle": (item.get("ig_handle") or item.get("instagram_handle") or "").strip().lstrip("@"),
            "threads_handle": (item.get("handle") or item.get("threads_handle") or "").strip().lstrip("@"),
            "scheduled_at": (item.get("schedule") or item.get("scheduled_at") or "").strip(),
            "page_dir": (item.get("page_dir") or "").strip(),
        }
    return manifest


async def _cmd_batch(args: argparse.Namespace) -> int:
    platform = args.platform.lower().strip()
    runner = PLATFORM_RUNNERS.get(platform)
    if not runner:
        emit_event("result", platform=platform, status="failed", message=f"Nền tảng '{platform}' chưa được hỗ trợ.")
        return 1

    raw = json.loads(Path(args.queue).read_text(encoding="utf-8"))
    items = raw.get("items", raw) if isinstance(raw, dict) else raw
    if not items:
        raise RuntimeError("Queue JSON không có item nào.")
    slice_items = items[args.start_index : args.start_index + args.limit]
    if not slice_items:
        raise RuntimeError("Không còn item nào trong dải start-index / limit đã chọn.")

    cdp_url, client, profile_id = _resolve_cdp(args)
    screenshot_dir = Path(args.screenshot_dir or (ENGINE_DIR.parent / "portable-data" / "publisher" / "screenshots"))
    code = 0

    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(cdp_url)
        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        for idx, raw_item in enumerate(slice_items, 1):
            manifest = _apply_cli_overrides(_normalize_queue_item(raw_item), args)
            sched = None if getattr(args, "publish_now", False) else (manifest.get("scheduled_at") or None)
            emit_event(
                "log",
                platform=platform,
                message=f"[{idx}/{len(slice_items)}] Đang xử lý {manifest['folder_name']} ({args.mode})...",
            )
            try:
                res = await runner(context, manifest, args.mode, sched, screenshot_dir)
                _maybe_record_log(platform, manifest, res, getattr(args, "page_dir", None))
                emit_event("result", folder_name=manifest["folder_name"], **res.to_dict())
            except SecurityGateError as gate:
                emit_event(
                    "result",
                    folder_name=manifest["folder_name"],
                    platform=platform,
                    status="blocked",
                    mode=args.mode,
                    message=gate.reason,
                    screenshot=gate.screenshot_path or "",
                )
                code = 2
                break
            except Exception as exc:
                emit_event(
                    "result",
                    folder_name=manifest["folder_name"],
                    platform=platform,
                    status="failed",
                    mode=args.mode,
                    message=str(exc),
                    screenshot="",
                )
                code = 1
                break

            if idx < len(slice_items):
                time.sleep(float(args.delay_between))

    if getattr(args, "stop_after", False) and code == 0 and client and profile_id:
        client.stop_profile(profile_id)
    return code


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser(description="Hvideo x HBrowser Hybrid Publisher CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="Scan Hvideo outbox directory")
    p_scan.add_argument("--outbox", required=True)

    p_prof = sub.add_parser("profiles", help="List HBrowser profiles and CDP status")
    p_prof.add_argument("--api-url", default=None)

    p_start = sub.add_parser("start", help="Launch an HBrowser profile with CDP enabled")
    p_start.add_argument("--profile", required=True)
    p_start.add_argument("--restart-if-no-cdp", action="store_true")
    p_start.add_argument("--headless", action="store_true")
    p_start.add_argument("--api-url", default=None)

    p_stop = sub.add_parser("stop", help="Stop a running HBrowser profile")
    p_stop.add_argument("--profile", required=True)
    p_stop.add_argument("--api-url", default=None)

    p_open = sub.add_parser("open-studio", help="Open creator studio tab in HBrowser profile")
    p_open.add_argument("--cdp-url", default=None)
    p_open.add_argument("--profile", default=None)
    p_open.add_argument("--restart-if-no-cdp", action="store_true")
    p_open.add_argument("--api-url", default=None)
    p_open.add_argument("--platform", required=True, choices=sorted(STUDIO_URLS.keys()))

    p_insp = sub.add_parser("inspect", help="Inspect active creator Studio login, DOM & screenshot")
    p_insp.add_argument("--cdp-url", default=None)
    p_insp.add_argument("--profile", default=None)
    p_insp.add_argument("--restart-if-no-cdp", action="store_true")
    p_insp.add_argument("--api-url", default=None)
    p_insp.add_argument("--platform", required=True, choices=sorted(STUDIO_URLS.keys()))
    p_insp.add_argument("--channel-id", default=None)
    p_insp.add_argument("--fb-page-id", "--page-id", dest="fb_page_id", default=None)
    p_insp.add_argument("--fb-page-name", "--page-name", dest="fb_page_name", default=None)
    p_insp.add_argument("--ig-handle", dest="ig_handle", default=None)
    p_insp.add_argument("--threads-handle", "--handle", dest="threads_handle", default=None)
    p_insp.add_argument("--screenshot-dir", default=None)

    p_run = sub.add_parser("run", help="Publish / preview / draft a project manifest to a platform")
    p_run.add_argument("--cdp-url", default=None)
    p_run.add_argument("--profile", default=None)
    p_run.add_argument("--restart-if-no-cdp", action="store_true")
    p_run.add_argument("--stop-after", action="store_true")
    p_run.add_argument("--api-url", default=None)
    p_run.add_argument("--platform", required=True, choices=sorted(PLATFORM_RUNNERS.keys()))
    p_run.add_argument("--manifest", required=True, help="Path to publish_manifest.json or project dir")
    p_run.add_argument("--mode", choices=["preview", "draft", "publish"], default="preview")
    p_run.add_argument("--schedule", default=None, help="Optional YYYY-MM-DD HH:MM")
    p_run.add_argument("--publish-now", action="store_true")
    p_run.add_argument("--screenshot-dir", default=None)
    p_run.add_argument("--sound", default=None, help="TikTok Studio sound search query")
    p_run.add_argument("--sound-match", default=None, help="TikTok Studio track substring match")
    p_run.add_argument("--sound-db", type=float, default=None, help="TikTok background sound volume in dB")
    p_run.add_argument("--channel-id", default=None, help="YouTube Studio UC... channel ID")
    p_run.add_argument("--visibility", choices=["public", "unlisted", "private"], default=None)
    p_run.add_argument("--fb-page-id", "--page-id", dest="fb_page_id", default=None, help="Meta Business Suite asset_id")
    p_run.add_argument("--fb-page-name", "--page-name", dest="fb_page_name", default=None, help="Facebook Page name guard")
    p_run.add_argument("--ig-handle", dest="ig_handle", default=None, help="Instagram @handle on Meta Business Suite")
    p_run.add_argument("--threads-handle", "--handle", dest="threads_handle", default=None, help="Threads @handle")
    p_run.add_argument("--page-dir", default=None, help="Optional folder to append log.md & scoreboard.csv")
    p_run.add_argument("--hook", default=None)
    p_run.add_argument("--credit", default=None)

    p_bat = sub.add_parser("batch", help="Upload and schedule a JSON queue sequentially")
    p_bat.add_argument("--cdp-url", default=None)
    p_bat.add_argument("--profile", default=None)
    p_bat.add_argument("--restart-if-no-cdp", action="store_true")
    p_bat.add_argument("--stop-after", action="store_true")
    p_bat.add_argument("--api-url", default=None)
    p_bat.add_argument("--platform", required=True, choices=sorted(PLATFORM_RUNNERS.keys()))
    p_bat.add_argument("--queue", required=True)
    p_bat.add_argument("--mode", choices=["preview", "draft", "publish"], default="preview")
    p_bat.add_argument("--publish-now", action="store_true")
    p_bat.add_argument("--start-index", type=int, default=0)
    p_bat.add_argument("--limit", type=int, default=99)
    p_bat.add_argument("--delay-between", type=float, default=4.0)
    p_bat.add_argument("--screenshot-dir", default=None)
    p_bat.add_argument("--sound", default=None)
    p_bat.add_argument("--sound-match", default=None)
    p_bat.add_argument("--sound-db", type=float, default=None)
    p_bat.add_argument("--channel-id", default=None)
    p_bat.add_argument("--visibility", choices=["public", "unlisted", "private"], default=None)
    p_bat.add_argument("--fb-page-id", "--page-id", dest="fb_page_id", default=None)
    p_bat.add_argument("--fb-page-name", "--page-name", dest="fb_page_name", default=None)
    p_bat.add_argument("--ig-handle", dest="ig_handle", default=None)
    p_bat.add_argument("--threads-handle", "--handle", dest="threads_handle", default=None)
    p_bat.add_argument("--page-dir", default=None)
    p_bat.add_argument("--hook", default=None)
    p_bat.add_argument("--credit", default=None)

    def _add_niche_context_args(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--niche-name", default="")
        parser.add_argument("--profile-name", default="")
        parser.add_argument("--outbox-dir", default="")
        parser.add_argument("--page-dir", default="")
        parser.add_argument("--history-file", default="")
        parser.add_argument("--scout-file", default="")

    p_sr = sub.add_parser("scout-run", help="Crawl platforms, score viral potential with AI, and push to Hvideo")
    p_sr.add_argument("--campaign-file", required=True)
    p_sr.add_argument("--cdp-url", default=None)
    p_sr.add_argument("--profile", default=None)
    p_sr.add_argument("--restart-if-no-cdp", action="store_true")
    p_sr.add_argument("--api-url", default=None)
    p_sr.add_argument("--seen-file", default=None)
    p_sr.add_argument("--hvideo-url", default="http://127.0.0.1:8788")
    p_sr.add_argument("--hvideo-exe", default=r"D:\Hvideo-Portable\Hvideo.exe")
    p_sr.add_argument("--dry-run", action="store_true")
    p_sr.add_argument("--show-window", action="store_true", help="Keep browser window visible during CDP scraping")
    _add_niche_context_args(p_sr)

    p_ss = sub.add_parser("scout-suggest", help="AI auto-discover keywords & competitor channels from niche, history & live trends")
    p_ss.add_argument("--campaign-file", required=True)
    p_ss.add_argument("--hvideo-url", default="http://127.0.0.1:8788")
    p_ss.add_argument("--hvideo-exe", default=r"D:\Hvideo-Portable\Hvideo.exe")
    _add_niche_context_args(p_ss)

    p_sp = sub.add_parser("scout-push", help="Push selected scout candidates to Hvideo AutoPilot")
    p_sp.add_argument("--campaign-file", required=True)
    p_sp.add_argument("--candidates-file", required=True)
    p_sp.add_argument("--hvideo-url", default="http://127.0.0.1:8788")
    p_sp.add_argument("--hvideo-exe", default=r"D:\Hvideo-Portable\Hvideo.exe")

    p_ws = sub.add_parser("window-state", help="Minimize or restore a CDP browser window")
    p_ws.add_argument("--cdp-url", default=None)
    p_ws.add_argument("--profile", default=None)
    p_ws.add_argument("--restart-if-no-cdp", action="store_true")
    p_ws.add_argument("--api-url", default=None)
    p_ws.add_argument("--state", choices=["normal", "minimized"], default="normal")

    p_wr = sub.add_parser("warmup-run", help="Run a profile warm-up & niche browsing session")
    p_wr.add_argument("--plan-file", required=True)
    p_wr.add_argument("--cdp-url", default=None)
    p_wr.add_argument("--profile", default=None)
    p_wr.add_argument("--restart-if-no-cdp", action="store_true")
    p_wr.add_argument("--api-url", default=None)
    p_wr.add_argument("--history-file", default=None)
    p_wr.add_argument("--screenshot-dir", default=None)
    p_wr.add_argument("--hvideo-url", default="http://127.0.0.1:8788")
    p_wr.add_argument("--hvideo-exe", default=r"D:\Hvideo-Portable\Hvideo.exe")
    p_wr.add_argument("--dry-run", action="store_true")
    p_wr.add_argument("--show-window", action="store_true")
    p_wr.add_argument("--disabled-skills", default="")
    p_wr.add_argument("--page-dir", default="")
    p_wr.add_argument("--account-file", default=None)

    p_cms = sub.add_parser("channel-metrics-sync", help="Scrape live channel metrics over CDP for a profile")
    p_cms.add_argument("--cdp-url", required=True)
    p_cms.add_argument("--account-file", required=True)
    p_cms.add_argument("--quick", action="store_true")

    p_wa = sub.add_parser("warmup-autofill", help="AI auto-discover warm-up keywords & niche persona")
    p_wa.add_argument("--llm-file", default=None)
    p_wa.add_argument("--hvideo-url", default="http://127.0.0.1:8788")
    p_wa.add_argument("--hvideo-exe", default=r"D:\Hvideo-Portable\Hvideo.exe")
    _add_niche_context_args(p_wa)

    p_wsk = sub.add_parser("warmup-skills", help="List built-in and custom warm-up platform skills")
    p_wsk.add_argument("--disabled-skills", default="")

    p_wlt = sub.add_parser("warmup-llm-test", help="Test Local LLM connectivity and list models")
    p_wlt.add_argument("--llm-file", required=True)
    p_wlt.add_argument("--hvideo-url", default="http://127.0.0.1:8788")
    p_wlt.add_argument("--hvideo-exe", default=r"D:\Hvideo-Portable\Hvideo.exe")

    sub.add_parser("warmup-llm-stop", help="Stop local Ternary-Bonsai-2.5 llama-server to release VRAM")

    p_wip = sub.add_parser("warmup-idea-push", help="Push a captured WarmupIdea to Hvideo AutoPilot")
    p_wip.add_argument("--idea-file", required=True)
    p_wip.add_argument("--plan-file", default=None)
    p_wip.add_argument("--target-lang", default="")
    p_wip.add_argument("--hvideo-url", default="http://127.0.0.1:8788")
    p_wip.add_argument("--hvideo-exe", default=r"D:\Hvideo-Portable\Hvideo.exe")

    args = ap.parse_args()
    if args.cmd == "scan":
        items = scan_outbox(args.outbox)
        print(json.dumps(items, indent=2, ensure_ascii=False))
        return

    if args.cmd == "profiles":
        client = ShardLocalClient(api_url=args.api_url)
        print(json.dumps(client.list_profiles(), indent=2, ensure_ascii=False))
        return

    if args.cmd == "start":
        client = ShardLocalClient(api_url=args.api_url)
        prof, _ = client.ensure_cdp(args.profile, restart_if_no_cdp=args.restart_if_no_cdp, headless=args.headless)
        print(json.dumps({"profile_id": prof["id"], "name": prof.get("name"), "cdp": prof.get("cdp")}, indent=2, ensure_ascii=False))
        return

    if args.cmd == "stop":
        client = ShardLocalClient(api_url=args.api_url)
        prof = client.resolve_profile(args.profile)
        print(json.dumps(client.stop_profile(prof["id"]), indent=2, ensure_ascii=False))
        return

    if args.cmd == "open-studio":
        ws, _, _ = _resolve_cdp(args)
        sys.exit(asyncio.run(_cmd_open_studio(ws, args.platform)))

    if args.cmd == "inspect":
        sys.exit(asyncio.run(_cmd_inspect(args)))

    if args.cmd == "run":
        sys.exit(asyncio.run(_cmd_run(args)))

    if args.cmd == "batch":
        sys.exit(asyncio.run(_cmd_batch(args)))

    if args.cmd == "scout-run":
        sys.exit(asyncio.run(_cmd_scout_run(args)))

    if args.cmd == "scout-suggest":
        sys.exit(_cmd_scout_suggest(args))

    if args.cmd == "scout-push":
        sys.exit(_cmd_scout_push(args))

    if args.cmd == "window-state":
        sys.exit(asyncio.run(_cmd_window_state(args)))

    if args.cmd == "warmup-run":
        sys.exit(asyncio.run(_cmd_warmup_run(args)))

    if args.cmd == "warmup-autofill":
        sys.exit(_cmd_warmup_autofill(args))

    if args.cmd == "warmup-skills":
        sys.exit(_cmd_warmup_skills(args))

    if args.cmd == "warmup-llm-test":
        sys.exit(_cmd_warmup_llm_test(args))

    if args.cmd == "warmup-llm-stop":
        sys.exit(_cmd_warmup_llm_stop(args))

    if args.cmd == "warmup-idea-push":
        sys.exit(_cmd_warmup_idea_push(args))

    if args.cmd == "channel-metrics-sync":
        sys.exit(asyncio.run(_cmd_channel_metrics_sync(args)))


if __name__ == "__main__":
    main()
