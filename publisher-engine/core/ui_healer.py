"""Self-healing UI locator engine (Multi-selector -> Local Cache -> AI DOM Inspection)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Sequence


def resolve_selector_cache_path(cache_path: Path | None = None) -> Path:
    """Resolve persistent JSON cache file for healed UI selectors."""
    if cache_path is not None:
        return cache_path
    env_p = os.environ.get("HBROWSER_SELECTOR_CACHE", "").strip()
    if env_p:
        return Path(env_p)
    repo_root = Path(__file__).resolve().parents[2]
    portable_pub = repo_root / "portable-data" / "publisher"
    if portable_pub.is_dir():
        return portable_pub / "selector_cache.json"
    return repo_root / ".tmp" / "selector_cache.json"


def load_selector_cache(cache_path: Path | None = None) -> dict[str, dict[str, Any]]:
    path = resolve_selector_cache_path(cache_path)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def save_healed_selector(
    platform: str,
    action_key: str,
    selector: str,
    *,
    url: str = "",
    reason: str = "",
    cache_path: Path | None = None,
) -> None:
    path = resolve_selector_cache_path(cache_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = load_selector_cache(path)
        data[f"{platform}:{action_key}"] = {
            "selector": selector,
            "url": url[:240],
            "reason": reason[:200],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


async def collect_interactive_dom(page: Any, limit: int = 80) -> list[dict[str, Any]]:
    """Collect visible interactive UI elements without reading any auth tokens or cookies."""
    items = await page.evaluate(
        """(maxItems) => {
            const nodes = Array.from(document.querySelectorAll(
                'button, [role="button"], input, textarea, [contenteditable="true"], [role="textbox"], ' +
                '[role="combobox"], [role="spinbutton"], [role="radio"], a[role="button"], label'
            ));
            const out = [];
            for (const el of nodes) {
                if (out.length >= maxItems) break;
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                const hidden = style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0';
                if (hidden && (el.tagName || '').toLowerCase() !== 'input') continue;
                if (rect.width <= 0 && rect.height <= 0 && (el.getAttribute('type') || '').toLowerCase() !== 'file') continue;
                const text = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
                out.push({
                    tag: (el.tagName || '').toLowerCase(),
                    role: el.getAttribute('role') || '',
                    type: el.getAttribute('type') || '',
                    name: el.getAttribute('name') || '',
                    id: el.id || '',
                    dataE2e: el.getAttribute('data-e2e') || '',
                    ariaLabel: (el.getAttribute('aria-label') || '').slice(0, 80),
                    placeholder: (el.getAttribute('placeholder') || '').slice(0, 80),
                    text,
                    disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
                    x: Math.round(rect.x),
                    y: Math.round(rect.y),
                    w: Math.round(rect.width),
                    h: Math.round(rect.height),
                });
            }
            return out;
        }""",
        limit,
    )
    return items if isinstance(items, list) else []


def _escape_attr(val: str) -> str:
    return val.replace("\\", "\\\\").replace("'", "\\'")


_HEURISTIC_STOPWORDS: frozenset[str] = frozenset(
    {
        "to",
        "for",
        "the",
        "and",
        "or",
        "in",
        "on",
        "of",
        "with",
        "a",
        "an",
        "button",
        "tab",
        "option",
        "input",
        "field",
        "text",
        "textbox",
        "box",
        "step",
        "bottom",
        "future",
        "time",
        "date",
        "meta",
        "business",
        "suite",
        "facebook",
        "instagram",
        "tiktok",
        "youtube",
        "studio",
        "reels",
        "composer",
        "publish",
        "post",
        "video",
        "file",
    }
)
_EXCLUDED_NAV_TEXTS: tuple[str, ...] = (
    "trước",
    "quay lại",
    "previous",
    "back",
    "meta business suite",
    "chuyển tài khoản",
    "thông báo",
    "trợ giúp",
    "góp ý cho chúng tôi",
)


def _is_nav_chrome(item: dict[str, Any]) -> bool:
    role = str(item.get("role") or "").lower()
    if role == "link":
        return True
    txt = str(item.get("text") or "").replace("\u200b", "").strip().lower()
    al = str(item.get("ariaLabel") or "").strip().lower()
    return any(x == txt or x == al for x in _EXCLUDED_NAV_TEXTS)


def heuristic_selector_from_dom(dom_items: list[dict[str, Any]], goal_hint: str) -> str | None:
    """Fast deterministic fallback when LLM is offline: rank elements by strict keyword overlap."""
    tokens = [
        t
        for t in re.split(r"[\s/,|()_-]+", goal_hint.lower())
        if len(t) >= 2 and t not in _HEURISTIC_STOPWORDS
    ]
    if not tokens:
        return None
    best_score = 0
    best_item: dict[str, Any] | None = None
    for item in dom_items:
        if item.get("disabled") or _is_nav_chrome(item):
            continue
        blob = " ".join(
            [
                str(item.get("ariaLabel") or ""),
                str(item.get("placeholder") or ""),
                str(item.get("dataE2e") or ""),
                str(item.get("text") or "").replace("\u200b", ""),
                str(item.get("name") or ""),
            ]
        ).lower()
        score = sum(1 for tok in tokens if tok in blob)
        if score > best_score:
            best_score = score
            best_item = item

    if not best_item or best_score <= 0:
        return None
    if best_item.get("dataE2e"):
        return f"[data-e2e='{_escape_attr(str(best_item['dataE2e']))}']"
    if best_item.get("ariaLabel"):
        tag = best_item.get("tag") or "*"
        return f"{tag}[aria-label='{_escape_attr(str(best_item['ariaLabel']))}']"
    if best_item.get("placeholder"):
        tag = best_item.get("tag") or "input"
        return f"{tag}[placeholder='{_escape_attr(str(best_item['placeholder']))}']"
    if best_item.get("id") and re.match(r"^[A-Za-z_][A-Za-z0-9_-]{2,}$", str(best_item["id"])):
        return f"#{best_item['id']}"
    if best_item.get("text"):
        txt = str(best_item["text"]).replace("\u200b", "").strip().replace('"', '\\"')
        if not txt:
            return None
        tag = f"[role='{best_item['role']}']" if best_item.get("role") else (best_item.get("tag") or "button")
        return f'{tag}:has-text("{txt}")'
    return None


def _ask_llm_for_selector(
    platform: str,
    action_key: str,
    goal_hint: str,
    url: str,
    dom_items: list[dict[str, Any]],
) -> tuple[str | None, str]:
    """Query LLM with visible interactive DOM summary to recover from UI/UX updates."""
    try:
        from scout.analyzer import _call_llm_json, _strip_json_response, load_llm_config
    except Exception:
        return None, "missing scout.analyzer"

    llm_cfg = load_llm_config()
    if not llm_cfg.get("base_url") and not llm_cfg.get("gemini_api_key"):
        return None, "no llm configured"

    compact_dom = json.dumps(dom_items[:70], ensure_ascii=False)
    prompt = (
        f"Bạn là kỹ sư tự động hóa Playwright/Patchright cho nền tảng {platform.upper()}.\n"
        f"Selector chuẩn cho bước `{action_key}` vừa không tìm thấy trên trang ({url}).\n"
        f"Mục tiêu cần tìm: {goal_hint}\n\n"
        "Danh sách phần tử UI đang hiển thị trên DOM:\n"
        f"{compact_dom}\n\n"
        "Hãy chọn đúng 1 phần tử khớp mục tiêu nhất và trả về DUY NHẤT JSON:\n"
        '{"selector": "<CSS hoặc Playwright selector chính xác>", "confidence": 0.9, "reason": "<ngắn gọn>"}\n'
        "Quy tắc: Không trả selector quá chung chung như 'button' hoặc 'div'. KHÔNG dùng ':text-is(...)'. "
        "Ưu tiên [data-e2e=...], [aria-label=...], [placeholder=...], #id, hoặc role+:has-text(...)."
    )
    raw = _call_llm_json(prompt, llm_cfg)
    if not raw:
        return None, "empty llm response"
    try:
        parsed = json.loads(_strip_json_response(raw))
        sel = str(parsed.get("selector") or "").strip()
        sel = sel.replace(":text-is(", ":has-text(")
        conf = float(parsed.get("confidence") or 0.0)
        reason = str(parsed.get("reason") or "").strip()
        if sel and sel.lower() not in {"button", "div", "input", "span", "a"} and conf >= 0.35:
            return sel, reason
    except Exception:
        pass
    return None, "invalid llm json"


async def _find_matching_locator(page: Any, selector: str, *, require_visible: bool = True) -> Any | None:
    try:
        loc = page.locator(selector)
        cnt = await loc.count()
        if cnt <= 0:
            return None
        if not require_visible:
            return loc.first
        for idx in range(min(cnt, 6)):
            cand = loc.nth(idx)
            try:
                if await cand.is_visible():
                    return cand
            except Exception:
                continue
    except Exception:
        return None
    return None


async def locate_with_healing(
    page: Any,
    *,
    platform: str,
    action_key: str,
    selectors: Sequence[str],
    goal_hint: str,
    timeout: float = 15000,
    require_visible: bool = True,
    cache_path: Path | None = None,
    log_fn: Callable[[str], None] | None = None,
) -> tuple[Any, bool]:
    """Locate UI element using: 1) cached healed selector, 2) built-in fallbacks, 3) AI + heuristic DOM healing."""
    cache = load_selector_cache(cache_path)
    cache_key = f"{platform}:{action_key}"
    cached_sel = str((cache.get(cache_key) or {}).get("selector") or "").strip()

    ordered: list[str] = []
    seen: set[str] = set()
    for s in ([cached_sel] if cached_sel else []) + list(selectors):
        clean = str(s or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            ordered.append(clean)

    deadline = time.monotonic() + max(1.0, float(timeout) / 1000.0)
    while True:
        for sel in ordered:
            found = await _find_matching_locator(page, sel, require_visible=require_visible)
            if found is not None:
                if cached_sel and sel == cached_sel and log_fn:
                    log_fn(f"UI Cache hit [{action_key}] -> {sel}")
                return found, (bool(cached_sel) and sel == cached_sel)
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.4)

    if log_fn:
        log_fn(f"UI/UX có thể đã thay đổi tại '{action_key}' — đang tự động quét DOM & AI Self-Healing...")

    dom_items = await collect_interactive_dom(page)
    healed_sel, reason = await asyncio.to_thread(
        _ask_llm_for_selector,
        platform,
        action_key,
        goal_hint,
        getattr(page, "url", "") or "",
        dom_items,
    )
    if healed_sel:
        found = await _find_matching_locator(page, healed_sel, require_visible=require_visible)
        if found is not None:
            save_healed_selector(
                platform,
                action_key,
                healed_sel,
                url=getattr(page, "url", "") or "",
                reason=reason or "AI Self-Healing",
                cache_path=cache_path,
            )
            if log_fn:
                log_fn(f"AI Self-Healing đã tự sửa [{action_key}] -> {healed_sel}")
            return found, True

    heur_sel = heuristic_selector_from_dom(dom_items, goal_hint)
    if heur_sel:
        found = await _find_matching_locator(page, heur_sel, require_visible=require_visible)
        if found is not None:
            save_healed_selector(
                platform,
                action_key,
                heur_sel,
                url=getattr(page, "url", "") or "",
                reason="Heuristic DOM fallback",
                cache_path=cache_path,
            )
            if log_fn:
                log_fn(f"Heuristic Self-Healing đã tự sửa [{action_key}] -> {heur_sel}")
            return found, True

    raise TimeoutError(
        f"Không tìm thấy phần tử UI '{action_key}' ({platform}) ngay cả sau khi tự quét DOM / Self-Healing."
    )
