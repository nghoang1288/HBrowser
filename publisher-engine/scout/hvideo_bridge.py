"""REST API bridge to Hvideo Studio (auto-launch, health check, project push)."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from core.human_controller import emit_event
from .models import (
    ScoutCampaign,
    ScoutCandidate,
    _extract_video_key,
    detect_scout_platform,
    filter_target_platforms,
)

_TRACKING_QUERY_KEYS: frozenset[str] = frozenset(
    {
        "si",
        "feature",
        "pp",
        "t",
        "is_from_webapp",
        "sender_device",
        "fbclid",
        "igshid",
        "igsh",
        "_r",
        "_t",
    }
)


def normalize_source_url_key(url: str) -> str:
    """Normalize a source video URL to a canonical deduplication key across URL variants."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    plat = detect_scout_platform(raw)
    if plat:
        ext = _extract_video_key(plat, raw)
        if not ext and plat == "tiktok":
            m = re.search(r"/photo/(\d{8,25})", urlparse(raw).path)
            if m:
                ext = m.group(1)
        if ext:
            return f"{plat}:{ext}"
    parsed = urlparse(raw)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/")
    pairs: list[tuple[str, str]] = []
    for key, values in parse_qs(parsed.query, keep_blank_values=True).items():
        kl = key.lower()
        if kl.startswith("utm_") or kl in _TRACKING_QUERY_KEYS:
            continue
        for v in values:
            pairs.append((kl, v))
    pairs.sort()
    qs = urlencode(pairs)
    return f"{host}{path}?{qs}" if qs else f"{host}{path}"


def find_existing_hvideo_project(
    base: str,
    candidate: ScoutCandidate,
    client: httpx.Client | None = None,
) -> dict[str, Any] | None:
    """Check Hvideo `/api/projects` for an existing non-failed project matching this candidate."""
    try:
        if client is not None:
            resp = client.get(f"{base}/api/projects", timeout=6.0)
        else:
            with httpx.Client(timeout=6.0) as owned_client:
                resp = owned_client.get(f"{base}/api/projects")
        if resp.status_code != 200:
            return None
        data = resp.json()
    except Exception:
        return None

    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, list):
        return None

    cand_url_key = normalize_source_url_key(candidate.url)
    for proj in projects:
        if not isinstance(proj, dict):
            continue
        st = str(proj.get("status") or "").strip().lower()
        if st in {"failed", "error"}:
            continue
        pid = proj.get("id")
        if candidate.hvideo_project_id is not None and pid == candidate.hvideo_project_id:
            return proj
        meta = proj.get("publish_meta") if isinstance(proj.get("publish_meta"), dict) else {}
        meta_cid = str(meta.get("scout_candidate_id") or "").strip()
        if candidate.id and meta_cid and meta_cid == candidate.id:
            return proj
        proj_url_key = normalize_source_url_key(str(proj.get("source_url") or ""))
        if cand_url_key and proj_url_key and proj_url_key == cand_url_key:
            return proj
    return None


def _resolve_hvideo_root(hvideo_exe_path: str) -> Path | None:
    """Resolve Hvideo installation root directory from exe path or standard portable path."""
    candidates: list[Path] = []
    raw = str(hvideo_exe_path or "").strip()
    if raw:
        p = Path(raw)
        if p.is_dir():
            candidates.append(p)
        elif p.parent.name.lower() == "bin" and p.parent.parent.is_dir():
            candidates.append(p.parent.parent)
        elif p.parent.is_dir():
            candidates.append(p.parent)
    default_root = Path(r"D:\Hvideo-Portable")
    if default_root.is_dir():
        candidates.append(default_root)
    for root in candidates:
        if (root / "backend" / "main.py").is_file() or (root / "bin" / "hvideo.exe").is_file():
            return root
    return None


def _resolve_headless_python(hvideo_root: Path) -> Path | None:
    """Locate portable Python interpreter inside Hvideo root without invoking GUI executable."""
    for rel in (
        Path("runtime") / "python" / "python.exe",
        Path("runtime") / "python" / "pythonw.exe",
        Path(".venv") / "Scripts" / "python.exe",
    ):
        cand = hvideo_root / rel
        if cand.is_file():
            return cand
    return None


def _build_hvideo_headless_env(hvideo_root: Path) -> dict[str, str]:
    """Build subprocess environment matching Hvideo portable runtime (FFmpeg + UTF-8)."""
    env = os.environ.copy()
    tmp_dir = hvideo_root / "workspace" / ".tmp"
    logs_dir = hvideo_root / "workspace" / "logs"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    env["TMP"] = str(tmp_dir)
    env["TEMP"] = str(tmp_dir)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HVIDEO_ROOT"] = str(hvideo_root)

    extra_bins = [
        hvideo_root / "runtime" / "bin",
        hvideo_root / "bin",
        hvideo_root / "runtime" / "python",
        hvideo_root / "runtime" / "python" / "Scripts",
    ]
    cur_path = env.get("PATH", "")
    prepend = [str(p) for p in extra_bins if p.is_dir() and str(p).lower() not in cur_path.lower()]
    if prepend:
        env["PATH"] = f"{os.pathsep.join(prepend)}{os.pathsep}{cur_path}" if cur_path else os.pathsep.join(prepend)

    cur_pp = env.get("PYTHONPATH", "")
    root_str = str(hvideo_root)
    if root_str.lower() not in cur_pp.lower():
        env["PYTHONPATH"] = os.pathsep.join([p for p in (root_str, cur_pp) if p])
    return env


def check_hvideo_health(hvideo_url: str = "http://127.0.0.1:8788") -> dict[str, Any]:
    """Check whether the Hvideo FastAPI server is reachable."""
    base = str(hvideo_url or "http://127.0.0.1:8788").strip().rstrip("/")
    try:
        with httpx.Client(timeout=2.5) as client:
            resp = client.get(f"{base}/api/health")
            if resp.status_code == 200:
                data = resp.json()
                return {"online": True, "url": base, **(data if isinstance(data, dict) else {})}
    except Exception as exc:
        return {"online": False, "url": base, "error": str(exc)}
    return {"online": False, "url": base}


def ensure_hvideo_running(
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe_path: str = r"D:\Hvideo-Portable\Hvideo.exe",
    wait_sec: float = 25.0,
) -> bool:
    """Ensure Hvideo API + AutoPilot daemon is running headlessly in the background (never opens GUI window)."""
    base = str(hvideo_url or "http://127.0.0.1:8788").strip().rstrip("/")
    if check_hvideo_health(base).get("online"):
        return True

    hvideo_root = _resolve_hvideo_root(hvideo_exe_path)
    if not hvideo_root:
        raise RuntimeError(
            f"Không kết nối được Hvideo API tại {base} và không tìm thấy thư mục cài đặt Hvideo ({hvideo_exe_path})."
        )

    parsed = urlparse(base)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 8788)

    py_exe = _resolve_headless_python(hvideo_root)
    main_py = hvideo_root / "backend" / "main.py"
    cli_exe = hvideo_root / "bin" / "hvideo.exe"
    env = _build_hvideo_headless_env(hvideo_root)
    log_path = hvideo_root / "workspace" / "logs" / "server.log"

    win_flags = (
        int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        | int(getattr(subprocess, "DETACHED_PROCESS", 0x00000008))
        | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
    )
    popen_kwargs: dict[str, Any] = {
        "cwd": str(hvideo_root),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = win_flags

    if py_exe and main_py.is_file():
        cmd = [
            str(py_exe),
            "-m",
            "uvicorn",
            "backend.main:app",
            "--host",
            host,
            "--port",
            str(port),
        ]
        emit_event(
            "scout_log",
            platform="hvideo",
            message=f"Đang khởi chạy ngầm Hvideo API ({host}:{port}) — không mở cửa sổ...",
        )
        with log_path.open("a", encoding="utf-8", errors="replace") as log_fh:
            subprocess.Popen(cmd, stdout=log_fh, stderr=subprocess.STDOUT, **popen_kwargs)
    elif cli_exe.is_file():
        emit_event(
            "scout_log",
            platform="hvideo",
            message="Đang khởi chạy ngầm Hvideo Server CLI (headless)...",
        )
        with log_path.open("a", encoding="utf-8", errors="replace") as log_fh:
            subprocess.Popen(
                [str(cli_exe), "server", "start", "--no-tray"],
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )
    else:
        raise RuntimeError(
            f"Không tìm thấy runtime Python/CLI headless trong {hvideo_root} để bật Hvideo API ngầm."
        )

    deadline = time.monotonic() + max(5.0, float(wait_sec))
    while time.monotonic() < deadline:
        if check_hvideo_health(base).get("online"):
            emit_event("scout_log", platform="hvideo", message="Hvideo API ngầm đã sẵn sàng.")
            return True
        time.sleep(0.4)

    raise RuntimeError(
        f"Đã khởi chạy Hvideo API ngầm trong {hvideo_root} nhưng {base} không phản hồi sau {wait_sec:.0f}s."
    )


def _effective_max_duration(campaign: ScoutCampaign) -> float:
    raw = float(getattr(campaign, "max_duration_sec", 600.0) or 600.0)
    return min(900.0, raw) if raw > 0 else 600.0


def build_hvideo_project_payload(candidate: ScoutCandidate, campaign: ScoutCampaign) -> dict[str, Any]:
    """Build POST /api/projects payload preserving Niche, Highlight vs Full-Episode & Voice metadata."""
    is_en = str(getattr(campaign, "target_lang", "vi") or "vi").strip().lower().startswith("en")
    target_lang = "en" if is_en else "vi"
    highlight_mode = bool(getattr(campaign, "highlight_mode", True))
    raw_tts = str(getattr(campaign, "tts_engine", "") or "").strip().lower()
    eff_tts = raw_tts or ("edge-tts" if is_en else "vieneu")
    title = (candidate.ai_title_vi or candidate.title or ("Viral Short" if is_en else "Video Viral"))[:90]
    hook_text = (candidate.ai_hook_vi or title)[:56]
    src_plat = str(candidate.platform or "").strip().lower() or detect_scout_platform(candidate.url)
    targets = filter_target_platforms(
        list(campaign.target_publish_platforms or ["tiktok", "youtube", "facebook"]),
        source_platform=src_plat,
        source_url=candidate.url,
        avoid_same_platform=bool(getattr(campaign, "avoid_same_platform_repost", True)),
    )
    asr_cfg: dict[str, Any] = {"strict_publish_gate": False}
    payload: dict[str, Any] = {
        "title": title,
        "source_url": candidate.url,
        "tts_engine": eff_tts,
        "asr_config": asr_cfg,
        "video_settings": {
            "aspect_ratio": "9:16",
            "background_mode": "blur",
            "highlight_mode": highlight_mode,
            "highlight_min_sec": 35.0,
            "highlight_max_sec": 58.0,
            "highlight_trigger_sec": 65.0,
        },
        "publish_meta": {
            "niche_id": campaign.niche_preset_id,
            "scout_campaign_id": campaign.id,
            "scout_candidate_id": candidate.id,
            "source_platform": src_plat,
            "target_lang": target_lang,
            "auto_schedule": bool(campaign.auto_schedule_publish),
            "ai_title": title,
            "hook_text": hook_text,
            "ai_hashtags": list(candidate.ai_hashtags or []),
            "target_platforms": targets,
            "direct_video_url": candidate.download_url,
        },
        "auto_start": True,
        "auto_publish": True,
    }
    if is_en:
        asr_cfg.update(
            {
                "target_lang": "en",
                "tts_engine": eff_tts,
                "rewrite_script": True,
            }
        )
    else:
        asr_cfg.update(
            {
                "target_lang": "vi",
                "tts_engine": eff_tts,
                "separate_vocals": True,
                "diarization_enabled": True,
                "rewrite_script": False,
            }
        )
    return payload


def push_candidate_to_hvideo(
    candidate: ScoutCandidate,
    campaign: ScoutCampaign,
    hvideo_url: str = "http://127.0.0.1:8788",
    hvideo_exe_path: str = r"D:\Hvideo-Portable\Hvideo.exe",
    force: bool = False,
) -> dict[str, Any]:
    """Ensure Hvideo is running and enqueue the candidate into Hvideo AutoPilot (deduplicated unless forced)."""
    max_dur = _effective_max_duration(campaign)
    if candidate.duration_sec > max_dur:
        raise ValueError(
            f"Video dài {candidate.duration_sec / 60.0:.1f} phút vượt giới hạn tối đa "
            f"{max_dur / 60.0:.1f} phút cho Short/Reel — không đẩy sang Hvideo."
        )
    base = str(hvideo_url or "http://127.0.0.1:8788").strip().rstrip("/")
    ensure_hvideo_running(base, hvideo_exe_path)
    payload = build_hvideo_project_payload(candidate, campaign)
    with httpx.Client(timeout=20.0) as client:
        if not force:
            existing = find_existing_hvideo_project(base, candidate, client=client)
            if existing is not None:
                return {**existing, "_deduplicated": True}
        resp = client.post(f"{base}/api/projects", json=payload)
        resp.raise_for_status()
        data = resp.json()
    project = data.get("project") if isinstance(data, dict) else {}
    return project if isinstance(project, dict) else {}
