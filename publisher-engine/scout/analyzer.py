"""Viral velocity scoring and LLM-based Niche/Hook analyzer."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any

import httpx

from core.human_controller import emit_event
from .models import ScoutCampaign, ScoutCandidate

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)
_THINK_RE = re.compile(r"<think>[\s\S]*?(?:</think>|$)\s*", re.IGNORECASE)

_DEFAULT_FALLBACK_MODELS: tuple[str, ...] = (
    "gpt-6.2-astra",
    "gemini-4-hydrogen",
    "deepseek-ai/DeepSeek-V4.1-Flash-1017",
    "gemini-3.8-flash",
)


def _strip_json_response(raw: str) -> str:
    txt = _THINK_RE.sub("", str(raw or "")).strip()
    m = _FENCED_JSON_RE.search(txt)
    if m:
        txt = m.group(1).strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        s = txt.find(opener)
        e = txt.rfind(closer)
        if s >= 0 and e > s:
            return txt[s : e + 1]
    return txt


def compute_base_viral_score(c: ScoutCandidate, now_ts: float | None = None) -> ScoutCandidate:
    """Compute deterministic 0-100 viral velocity & engagement score for a video candidate."""
    now = now_ts if now_ts is not None else time.time()
    if c.published_at > 0:
        c.age_hours = round(max(0.25, (now - c.published_at) / 3600.0), 2)
    else:
        c.age_hours = max(0.25, float(c.age_hours or 24.0))

    # Douyin/Xiaohongshu search feeds often expose likes without play_count; estimate views safely.
    eff_views = c.views if c.views > 0 else (c.likes * 15 if c.likes > 0 else 0)
    c.views_per_hour = round(eff_views / c.age_hours, 2)
    if c.likes > 0 or c.comments > 0 or c.shares > 0 or eff_views == 0:
        c.engagement_rate = round(
            (c.likes + c.comments * 2.0 + c.shares * 3.0) / max(eff_views, 1),
            4,
        )
    else:
        # View-only feeds (e.g. YouTube flat list, Facebook DOM) omit like/comment counts;
        # estimate realistic engagement from view scale instead of penalizing with 0%.
        c.engagement_rate = round(min(0.085, 0.025 + math.log10(max(eff_views, 10)) * 0.008), 4)

    velocity_score = min(45.0, math.log10(max(c.views_per_hour, 1.0) + 1.0) * 10.0)
    engagement_score = min(30.0, c.engagement_rate * 220.0)

    if c.age_hours <= 24.0:
        recency_score = 15.0
    elif c.age_hours <= 72.0:
        recency_score = 10.0
    elif c.age_hours <= 168.0:
        recency_score = 5.0
    else:
        recency_score = 2.0

    bonus = 0.0
    if 10.0 <= c.duration_sec <= 90.0:
        bonus += 10.0
    elif 90.0 < c.duration_sec <= 180.0:
        bonus += 6.0
    elif c.duration_sec > 600.0:
        bonus -= 25.0
    if c.has_heatmap:
        bonus += 4.0

    total = max(0, min(100, round(velocity_score + engagement_score + recency_score + bonus)))
    c.base_viral_score = total
    c.viral_score = total
    return c


def _parse_dotenv_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


def _resolve_hvideo_root(hvideo_exe_path: str = "") -> Path | None:
    candidates: list[Path] = []
    if hvideo_exe_path:
        candidates.append(Path(hvideo_exe_path).resolve().parent)
    env_root = os.environ.get("HVIDEO_ROOT", "").strip()
    if env_root:
        candidates.append(Path(env_root))
    engine_parent = Path(__file__).resolve().parents[3]
    candidates.append(Path(r"D:\Hvideo-Portable"))
    candidates.append(engine_parent / "Hvideo")
    candidates.append(Path(r"E:\Code linh tinh\Hvideo"))
    for cand in candidates:
        if cand.is_dir() and ((cand / ".env").is_file() or (cand / "Hvideo.exe").is_file() or (cand / "backend").is_dir()):
            return cand
    return None


def load_llm_config(hvideo_url: str = "http://127.0.0.1:8788", hvideo_exe_path: str = "") -> dict[str, Any]:
    """Load LLM endpoint, models, and unmasked API credentials shared with Hvideo."""
    cfg: dict[str, Any] = {
        "base_url": os.environ.get("SCRIPT_LLM_BASE_URL", "").strip().rstrip("/"),
        "api_key": os.environ.get("SCRIPT_LLM_API_KEY", "").strip(),
        "primary_model": os.environ.get("SCRIPT_LLM_MODEL", "gpt-6.2-sol").strip() or "gpt-6.2-sol",
        "fallback_models": list(_DEFAULT_FALLBACK_MODELS),
        "gemini_api_key": os.environ.get("GEMINI_API_KEY", "").strip(),
    }

    hvideo_root = _resolve_hvideo_root(hvideo_exe_path)
    if hvideo_root is not None:
        dotenv_vals = _parse_dotenv_file(hvideo_root / ".env")
        if not cfg["base_url"] and dotenv_vals.get("SCRIPT_LLM_BASE_URL"):
            cfg["base_url"] = dotenv_vals["SCRIPT_LLM_BASE_URL"].strip().rstrip("/")
        if not cfg["api_key"] and dotenv_vals.get("SCRIPT_LLM_API_KEY"):
            cfg["api_key"] = dotenv_vals["SCRIPT_LLM_API_KEY"].strip()
        if dotenv_vals.get("SCRIPT_LLM_MODEL"):
            cfg["primary_model"] = dotenv_vals["SCRIPT_LLM_MODEL"].strip()
        if not cfg["gemini_api_key"] and dotenv_vals.get("GEMINI_API_KEY"):
            cfg["gemini_api_key"] = dotenv_vals["GEMINI_API_KEY"].strip()

        llm_json = hvideo_root / "workspace" / "llm_settings.json"
        if llm_json.is_file():
            try:
                saved = json.loads(llm_json.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    if saved.get("primary_model"):
                        cfg["primary_model"] = str(saved["primary_model"]).strip()
                    if isinstance(saved.get("fallback_models"), list) and saved["fallback_models"]:
                        cfg["fallback_models"] = [str(m).strip() for m in saved["fallback_models"] if str(m).strip()]
            except Exception:
                pass

    base_api = str(hvideo_url or "").strip().rstrip("/")
    if base_api:
        try:
            with httpx.Client(timeout=3.5) as client:
                r = client.get(f"{base_api}/api/system/llm-settings")
                if r.status_code == 200:
                    remote = r.json()
                    if isinstance(remote, dict):
                        if remote.get("base_url"):
                            cfg["base_url"] = str(remote["base_url"]).strip().rstrip("/")
                        if remote.get("primary_model"):
                            cfg["primary_model"] = str(remote["primary_model"]).strip()
                        if isinstance(remote.get("fallback_models"), list) and remote["fallback_models"]:
                            cfg["fallback_models"] = [str(m).strip() for m in remote["fallback_models"] if str(m).strip()]
        except Exception:
            pass

    return cfg


def _apply_deterministic_fallback(
    cand: ScoutCandidate,
    min_viral_score: int,
    target_lang: str = "vi",
) -> None:
    is_en = str(target_lang or "vi").strip().lower().startswith("en")
    if is_en:
        if not cand.ai_title_vi:
            cand.ai_title_vi = (cand.title or f"Viral {cand.platform.title()} Clip")[:80]
        if not cand.ai_hook_vi:
            cand.ai_hook_vi = (cand.title or "Wait until you see how this ends!")[:48]
        if not cand.ai_hashtags:
            cand.ai_hashtags = ["#shorts", "#viral", "#fyp", "#trending", f"#{cand.platform}"]
        if not cand.ai_reason:
            cand.ai_reason = (
                f"Velocity {cand.views_per_hour:,.0f} views/hr · Engagement {cand.engagement_rate * 100:.1f}%"
            )
    else:
        if not cand.ai_title_vi:
            cand.ai_title_vi = (cand.title or f"Video {cand.platform.title()}")[:80]
        if not cand.ai_hook_vi:
            cand.ai_hook_vi = (cand.title or "Khoảnh khắc cực căng khó tin!")[:48]
        if not cand.ai_hashtags:
            cand.ai_hashtags = ["#xuhuong", "#viral", "#shorts", "#reels", f"#{cand.platform}"]
        if not cand.ai_reason:
            cand.ai_reason = (
                f"Tốc độ {cand.views_per_hour:,.0f} view/giờ · Tương tác {cand.engagement_rate * 100:.1f}%"
            )
    if cand.ai_verdict == "pending":
        cand.ai_verdict = "must_make" if cand.viral_score >= min_viral_score else "promising"


def _call_llm_json(prompt: str, llm_cfg: dict[str, Any]) -> str:
    base_url = str(llm_cfg.get("base_url") or "").strip().rstrip("/")
    api_key = str(llm_cfg.get("api_key") or "").strip()
    gemini_key = str(llm_cfg.get("gemini_api_key") or "").strip()

    if base_url:
        headers = {"Content-Type": "application/json"}
        if api_key and api_key != "your_api_key_here":
            headers["Authorization"] = f"Bearer {api_key}"
        models = [llm_cfg.get("primary_model"), *(llm_cfg.get("fallback_models") or [])]
        seen_models: list[str] = []
        for m in models:
            ms = str(m or "").strip()
            if ms and ms not in seen_models:
                seen_models.append(ms)
        for model in seen_models:
            try:
                with httpx.Client(timeout=45.0) as client:
                    resp = client.post(
                        f"{base_url}/chat/completions",
                        headers=headers,
                        json={
                            "model": model,
                            "temperature": 0.35,
                            "messages": [{"role": "user", "content": prompt}],
                        },
                    )
                    resp.raise_for_status()
                    return str(resp.json()["choices"][0]["message"]["content"])
            except Exception:
                continue

    if gemini_key:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gemini_key}"
            with httpx.Client(timeout=45.0) as client:
                resp = client.post(url, json={"contents": [{"parts": [{"text": prompt}]}]})
                resp.raise_for_status()
                return str(resp.json()["candidates"][0]["content"]["parts"][0]["text"])
        except Exception:
            pass

    return ""


def analyze_with_llm(
    candidates: list[ScoutCandidate],
    campaign: ScoutCampaign,
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe_path: str = "",
) -> list[ScoutCandidate]:
    """Score all candidates deterministically, then enrich Top 15 with AI Vietnamese hooks & verdicts."""
    now = time.time()
    for cand in candidates:
        compute_base_viral_score(cand, now_ts=now)

    candidates.sort(key=lambda c: c.base_viral_score, reverse=True)
    if not candidates:
        return candidates

    top_batch = candidates[:15]
    llm_cfg = load_llm_config(hvideo_url=hvideo_url, hvideo_exe_path=hvideo_exe_path)

    raw_items = [
        {
            "id": c.id,
            "platform": c.platform,
            "title": c.title[:160],
            "author": c.author[:60],
            "views": c.views,
            "likes": c.likes,
            "comments": c.comments,
            "shares": c.shares,
            "age_hours": c.age_hours,
            "views_per_hour": c.views_per_hour,
            "duration_sec": c.duration_sec,
            "has_heatmap": c.has_heatmap,
            "base_viral_score": c.base_viral_score,
        }
        for c in top_batch
    ]

    is_en = str(getattr(campaign, "target_lang", "vi") or "vi").strip().lower().startswith("en")
    if is_en:
        prompt = (
            "You are an expert US viral short-video strategist for TikTok Creator Rewards, Reels, and YouTube Shorts.\n"
            f"Niche Campaign: {campaign.name}\n"
            f"Keywords: {', '.join(campaign.keywords) or 'auto'}\n"
            "Evaluate each candidate video below for remaking/narrating into high-retention US English shorts.\n"
            "Return ONLY a JSON array (or {\"items\": [...]}) with objects having exact keys:\n"
            '- "id": exact candidate id\n'
            '- "ai_score": integer 0-100 (viral & niche fit potential)\n'
            '- "verdict": one of "must_make", "promising", "skip"\n'
            '- "ai_title_vi": catchy US English title (<= 70 chars)\n'
            '- "ai_hook_vi": punchy 3-second opening hook in US English (<= 48 chars, no emojis)\n'
            '- "ai_hashtags": array of 5-7 trending US English #hashtags\n'
            '- "ai_reason": concise 1-sentence English explanation why it is viral or worth making\n\n'
            f"Candidates:\n{json.dumps(raw_items, ensure_ascii=False)}"
        )
    else:
        prompt = (
            "You are an expert Vietnamese viral short-video strategist for TikTok, Reels, and YouTube Shorts.\n"
            f"Niche Campaign: {campaign.name}\n"
            f"Keywords: {', '.join(campaign.keywords) or 'auto'}\n"
            "Evaluate each candidate video below for remaking/dubbing into Vietnamese.\n"
            "Return ONLY a JSON array (or {\"items\": [...]}) with objects having exact keys:\n"
            '- "id": exact candidate id\n'
            '- "ai_score": integer 0-100 (viral & niche fit potential)\n'
            '- "verdict": one of "must_make", "promising", "skip"\n'
            '- "ai_title_vi": catchy Vietnamese title (<= 70 chars)\n'
            '- "ai_hook_vi": punchy 3-second opening hook in Vietnamese (<= 48 chars, no emojis)\n'
            '- "ai_hashtags": array of 5-7 trending Vietnamese #hashtags\n'
            '- "ai_reason": concise 1-sentence Vietnamese explanation why it is viral or worth making\n\n'
            f"Candidates:\n{json.dumps(raw_items, ensure_ascii=False)}"
        )

    emit_event(
        "scout_log",
        platform="ai",
        message=f"Đang phân tích {len(top_batch)} video nổi bật bằng AI ({llm_cfg.get('primary_model')})...",
    )
    raw = _call_llm_json(prompt, llm_cfg)
    if raw:
        try:
            parsed = json.loads(_strip_json_response(raw))
            rows = parsed.get("items") if isinstance(parsed, dict) else parsed
            if isinstance(rows, list):
                by_id = {c.id: c for c in top_batch}
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    cid = str(row.get("id") or "").strip()
                    cand = by_id.get(cid)
                    if not cand:
                        continue
                    try:
                        ai_sc = max(0, min(100, int(row.get("ai_score") or cand.base_viral_score)))
                    except (TypeError, ValueError):
                        ai_sc = cand.base_viral_score
                    cand.viral_score = max(0, min(100, round(0.45 * cand.base_viral_score + 0.55 * ai_sc)))
                    verdict = str(row.get("verdict") or "").strip().lower()
                    cand.ai_verdict = verdict if verdict in {"must_make", "promising", "skip"} else (
                        "must_make" if cand.viral_score >= campaign.min_viral_score else "promising"
                    )
                    cand.ai_title_vi = str(row.get("ai_title_vi") or "").strip()[:90]
                    cand.ai_hook_vi = str(row.get("ai_hook_vi") or "").strip()[:56]
                    tags = [str(t).strip() for t in (row.get("ai_hashtags") or []) if str(t).strip()]
                    if tags:
                        cand.ai_hashtags = tags[:8]
                    cand.ai_reason = str(row.get("ai_reason") or "").strip()[:240]
        except Exception:
            pass

    for cand in candidates:
        _apply_deterministic_fallback(cand, campaign.min_viral_score, target_lang=campaign.target_lang)

    candidates.sort(key=lambda c: c.viral_score, reverse=True)
    return candidates
