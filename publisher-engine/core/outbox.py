"""Scanner and loader for Hvideo Portable outbox export folders."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional


def _resolve_asset(project_dir: Path, declared_path: Optional[str], fallback_names: List[str]) -> Optional[str]:
    """Resolve an asset file path, preferring existing files inside the outbox project dir."""
    for name in fallback_names:
        candidate = project_dir / name
        if candidate.is_file():
            return str(candidate)
    if declared_path:
        p = Path(declared_path)
        if p.is_file():
            return str(p)
        rel = project_dir / p.name
        if rel.is_file():
            return str(rel)
    return declared_path


def load_manifest(manifest_or_dir: str | Path) -> Dict[str, Any]:
    """Load and normalize a single Hvideo ``publish_manifest.json`` file."""
    p = Path(manifest_or_dir)
    if p.is_dir():
        p = p / "publish_manifest.json"
    if not p.is_file():
        raise FileNotFoundError(f"publish_manifest.json not found at {p}")

    project_dir = p.parent
    raw = json.loads(p.read_text(encoding="utf-8"))

    video_path = _resolve_asset(project_dir, raw.get("video_path"), ["video.mp4", "output.mp4"])
    if not video_path and raw.get("rendered_video_path"):
        if Path(raw["rendered_video_path"]).is_file():
            video_path = raw["rendered_video_path"]

    thumbnail_path = _resolve_asset(project_dir, raw.get("thumbnail_path"), ["thumbnail.jpg", "thumbnail.png"])
    srt_path = _resolve_asset(project_dir, raw.get("srt_path"), ["subtitles.srt"])
    caption_path = _resolve_asset(project_dir, raw.get("caption_path"), ["caption.txt"])

    title = (raw.get("title") or "").strip()
    description = (raw.get("description") or "").strip()
    hashtags = raw.get("hashtags") or []
    if isinstance(hashtags, str):
        hashtags = [t.strip() for t in hashtags.split() if t.strip()]

    full_caption = (raw.get("full_caption") or "").strip()
    if not full_caption and caption_path and Path(caption_path).is_file():
        full_caption = Path(caption_path).read_text(encoding="utf-8").strip()
    if not full_caption:
        parts = [title, description, " ".join(hashtags)]
        full_caption = "\n\n".join(part for part in parts if part).strip()

    return {
        "folder_name": project_dir.name,
        "project_dir": str(project_dir),
        "manifest_path": str(p),
        "schema_version": raw.get("schema_version", "1.0"),
        "source_app": raw.get("source_app", "hvideo"),
        "project_id": raw.get("project_id"),
        "exported_at": raw.get("exported_at", ""),
        "title": title,
        "description": description,
        "hashtags": hashtags,
        "full_caption": full_caption,
        "hook_text": raw.get("hook_text", ""),
        "recap_text": raw.get("recap_text", ""),
        "thumbnail_hook": raw.get("thumbnail_hook", ""),
        "target_platforms": raw.get("target_platforms") or ["tiktok", "youtube", "facebook"],
        "scheduled_at": (raw.get("scheduled_at") or "").strip(),
        "publish_now": bool(raw.get("publish_now", True)),
        "video_path": video_path or "",
        "video_exists": bool(video_path and Path(video_path).is_file()),
        "thumbnail_path": thumbnail_path or "",
        "thumbnail_exists": bool(thumbnail_path and Path(thumbnail_path).is_file()),
        "srt_path": srt_path or "",
        "caption_path": caption_path or "",
        "source_url": raw.get("source_url", ""),
        "qa_score": raw.get("qa_score"),
        "qa_verdict": raw.get("qa_verdict", ""),
        "credit": (raw.get("credit") or "").strip(),
        "tiktok_sound": (raw.get("tiktok_sound") or raw.get("sound") or "").strip(),
        "tiktok_sound_match": (raw.get("tiktok_sound_match") or raw.get("sound_match") or "").strip(),
        "tiktok_sound_db": float(
            raw.get("tiktok_sound_db", raw.get("sound_db", -18.0))
            if raw.get("tiktok_sound_db") is not None or raw.get("sound_db") is not None
            else -18.0
        ),
        "youtube_visibility": (raw.get("youtube_visibility") or raw.get("visibility") or "public").strip().lower(),
        "youtube_channel_id": (raw.get("youtube_channel_id") or raw.get("channel_id") or "").strip(),
        "facebook_page_id": str(raw.get("facebook_page_id") or raw.get("page_id") or "").strip(),
        "facebook_page_name": (raw.get("facebook_page_name") or raw.get("page_name") or "").strip(),
        "instagram_handle": (raw.get("instagram_handle") or raw.get("ig_handle") or "").strip().lstrip("@"),
        "threads_handle": (raw.get("threads_handle") or raw.get("handle") or "").strip().lstrip("@"),
        "page_dir": (raw.get("page_dir") or "").strip(),
    }


def scan_outbox(outbox_dir: str | Path) -> List[Dict[str, Any]]:
    """Scan an Hvideo outbox directory for exported project folders."""
    root = Path(outbox_dir)
    if not root.is_dir():
        return []

    items: List[Dict[str, Any]] = []
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        manifest = entry / "publish_manifest.json"
        if not manifest.is_file():
            continue
        try:
            items.append(load_manifest(manifest))
        except Exception as exc:
            items.append(
                {
                    "folder_name": entry.name,
                    "project_dir": str(entry),
                    "manifest_path": str(manifest),
                    "error": str(exc),
                }
            )

    def _sort_key(item: Dict[str, Any]) -> tuple:
        pid = item.get("project_id")
        if isinstance(pid, int):
            return (1, pid, item.get("folder_name", ""))
        m = re.search(r"(\d+)$", item.get("folder_name", ""))
        num = int(m.group(1)) if m else 0
        return (0, num, item.get("folder_name", ""))

    items.sort(key=_sort_key, reverse=True)
    return items
