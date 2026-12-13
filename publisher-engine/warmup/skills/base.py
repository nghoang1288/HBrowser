"""Base interface and shared DOM helpers for Warm-up platform skill plugins."""
from __future__ import annotations

from abc import ABC, abstractmethod
import re
from typing import Any, List, Optional, Tuple

from core.human_controller import HumanController
from warmup.behavior import HumanBehavior
from warmup.models import FeedItem, SkillManifest


async def is_like_active(btn_locator: Any) -> bool:
    """Guard against unliking an already-liked post across EN/VI social UIs."""
    try:
        return bool(
            await btn_locator.evaluate(
                """el => {
                    const checkNode = (n) => {
                        if (!n) return false;
                        const ap = (n.getAttribute && n.getAttribute('aria-pressed')) || '';
                        if (ap.toLowerCase() === 'true') return true;
                        const al = ((n.getAttribute && n.getAttribute('aria-label')) || '').toLowerCase();
                        if (al && (
                            al.includes('unlike') ||
                            al.includes('remove like') ||
                            al.includes('bo thich') ||
                            al.includes('bỏ thích') ||
                            al.includes('đã thích')
                        )) return true;
                        return false;
                    };
                    if (checkNode(el)) return true;
                    const parentBtn = el.closest && el.closest('[role="button"], button');
                    if (checkNode(parentBtn)) return true;
                    // Check active red/blue heart/like SVG fill.
                    const svg = el.querySelector ? (el.tagName === 'SVG' ? el : el.querySelector('svg')) : null;
                    if (svg) {
                        const fill = (svg.getAttribute('fill') || getComputedStyle(svg).fill || '').toLowerCase();
                        if (fill.includes('254, 44, 85') || fill.includes('255, 48, 64') || fill.includes('rgb(237, 73, 86)') || fill === '#fe2c55' || fill === '#ff3040') {
                            return true;
                        }
                    }
                    return false;
                }"""
            )
        )
    except Exception:
        return False


def extract_hashtags(text: str) -> List[str]:
    return re.findall(r"#[\w\u00C0-\u024F\u1E00-\u1EFF]+", text or "", re.UNICODE)


class BaseWarmupSkill(ABC):
    """Abstract base class implemented by every warm-up platform skill plugin."""

    manifest: SkillManifest

    def __init__(self, manifest: SkillManifest) -> None:
        self.manifest = manifest

    @abstractmethod
    async def open_feed(
        self,
        ctrl: HumanController,
        behavior: HumanBehavior,
        mode: str,
        seed_query: Optional[str] = None,
    ) -> None:
        """Navigate to organic feed or niche search seed page."""

    @abstractmethod
    async def extract_visible_items(self, ctrl: HumanController) -> List[Tuple[FeedItem, Any]]:
        """Extract visible posts/videos currently near the viewport along with their DOM locators."""

    @abstractmethod
    async def like_item(self, ctrl: HumanController, item: FeedItem, handle: Any) -> bool:
        """Like the post cleanly via Motion input if not already liked. Return True if liked."""

    @abstractmethod
    async def advance_feed(self, ctrl: HumanController, behavior: HumanBehavior, mode: str) -> None:
        """Scroll or advance to the next post/video like a human user."""
