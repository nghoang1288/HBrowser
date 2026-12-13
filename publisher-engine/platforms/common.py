"""Shared types, URLs, and schedule validators across platform adapters."""
from __future__ import annotations

import csv
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

SCOREBOARD_FIELDS = [
    "post_id",
    "date",
    "time",
    "platform",
    "pillar",
    "format",
    "hook",
    "length_sec",
    "credit",
    "views_12h",
    "views_24h",
    "views_72h",
    "likes",
    "reposts_or_shares",
    "replies_or_comments",
    "saves_or_bookmarks",
    "followers_at_read",
    "test_name",
    "notes",
]

STUDIO_URLS: Dict[str, str] = {
    "tiktok": "https://www.tiktok.com/tiktokstudio/upload",
    "youtube": "https://studio.youtube.com",
    "facebook": "https://business.facebook.com/latest/reels_composer",
    "instagram": "https://business.facebook.com/latest/reels_composer",
    "threads": "https://www.threads.com/",
    "x": "https://x.com/compose/post",
}


@dataclass
class PublishResult:
    platform: str
    status: str  # preview_ready | draft_saved | scheduled | published | blocked | failed
    mode: str
    message: str
    screenshot: str = ""
    scheduled_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def parse_schedule_dt(
    raw: Optional[str],
    *,
    min_minutes_ahead: int = 15,
    max_days_ahead: Optional[int] = None,
    minute_step: Optional[int] = None,
) -> Optional[datetime]:
    """Parse ``YYYY-MM-DD HH:MM`` (or ISO string) and validate scheduling constraints."""
    if not raw or not str(raw).strip():
        return None
    s = str(raw).strip().replace("T", " ")[:16]
    try:
        dt = datetime.strptime(s, "%Y-%m-%d %H:%M")
    except ValueError as exc:
        raise ValueError(f"Định dạng lịch đăng '{raw}' không hợp lệ (cần YYYY-MM-DD HH:MM).") from exc

    now = datetime.now()
    if dt < now + timedelta(minutes=min_minutes_ahead):
        raise ValueError(f"Thời gian hẹn đăng ({dt:%Y-%m-%d %H:%M}) phải cách hiện tại ít nhất {min_minutes_ahead} phút.")
    if max_days_ahead is not None and dt > now + timedelta(days=max_days_ahead):
        raise ValueError(f"Thời gian hẹn đăng ({dt:%Y-%m-%d %H:%M}) vượt quá giới hạn {max_days_ahead} ngày.")
    if minute_step is not None and dt.minute % minute_step != 0:
        raise ValueError(f"Phút hẹn đăng phải là bội số của {minute_step} (hiện tại: {dt.minute:02d}).")
    return dt


def build_shot_path(screenshot_dir: Path, folder_name: str, platform: str, suffix: str = "") -> Path:
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    name = f"{folder_name}_{platform}{suffix}.png"
    return screenshot_dir / name


def clamp_caption(text: str, max_len: int) -> str:
    txt = (text or "").strip()
    if len(txt) <= max_len:
        return txt
    return txt[: max_len - 1].rstrip() + "…"


def record_post_log(
    page_dir: Optional[str | Path],
    platform_label: str,
    post_prefix: str,
    video_path: Path,
    title_or_caption: str,
    status_label: str,
    schedule_dt: Optional[datetime] = None,
    hook: str = "",
    credit: str = "",
) -> None:
    """Append an entry to log.md and scoreboard.csv inside the page tracking folder."""
    if not page_dir or not str(page_dir).strip():
        return
    pdir = Path(str(page_dir).strip())
    if not pdir.exists():
        return

    now = datetime.now()
    dt_use = schedule_dt or now
    post_id = f"{post_prefix}-{now:%Y%m%d-%H%M%S}"
    clean_summary = " ".join((title_or_caption or "").split())[:120]

    log_path = pdir / "log.md"
    line = (
        f"\n- [{now:%Y-%m-%d %H:%M}] **{platform_label}** ({status_label} -> {dt_use:%Y-%m-%d %H:%M}) "
        f"| `{video_path.name}` | Hook: `{hook}` | Credit: `{credit}` | {clean_summary}\n"
    )
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line)

    sb_path = pdir / "scoreboard.csv"
    need_header = not sb_path.exists() or sb_path.stat().st_size == 0
    row = {k: "" for k in SCOREBOARD_FIELDS}
    row.update(
        {
            "post_id": post_id,
            "date": dt_use.strftime("%Y-%m-%d"),
            "time": dt_use.strftime("%H:%M"),
            "platform": platform_label,
            "pillar": "Tips and tutorials",
            "format": "Vertical clip",
            "hook": hook,
            "credit": credit,
            "notes": f"{status_label}: {video_path.name}",
        }
    )
    with open(sb_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, SCOREBOARD_FIELDS)
        if need_header:
            writer.writeheader()
        writer.writerow(row)
