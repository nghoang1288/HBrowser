"""HBrowser hidden ``Motion`` CDP domain wrapper for Patchright pages.

Everything executes inside HBrowser's patched Chromium C++ input pipeline.
The domain is absent from ``/json/protocol`` and ``Schema.getDomains``.
Always attach to a PAGE target via ``await page.context.new_cdp_session(page)``.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional


class Motion:
    """Async CDP session wrapper for HBrowser's ``Motion.*`` domain."""

    def __init__(self, session: Any) -> None:
        self._session = session

    @classmethod
    async def attach(cls, page: Any) -> "Motion":
        """Open a page-scoped CDP session on ``page``."""
        context = getattr(page, "context", None)
        if context is not None and hasattr(context, "new_cdp_session"):
            return cls(await context.new_cdp_session(page))
        raise TypeError("Motion.attach requires a Patchright/Playwright Page with context.new_cdp_session")

    async def _call(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: float = 25.0,
    ) -> Dict[str, Any]:
        return await asyncio.wait_for(self._session.send(method, params or {}), timeout=timeout) or {}

    async def create_pointer(
        self,
        x: float,
        y: float,
        pace_scale: Optional[float] = None,
        seed: Optional[int] = None,
    ) -> None:
        """Initialize the virtual pointer at viewport coordinates (x, y)."""
        payload: Dict[str, Any] = {"x": float(x), "y": float(y)}
        if pace_scale is not None:
            payload["paceScale"] = float(pace_scale)
        if seed is not None:
            payload["seed"] = int(seed)
        await self._call("Motion.createPointer", payload)

    async def glide_to(self, x: float, y: float, target_width: Optional[float] = None) -> float:
        """Move pointer along a Fitts's-law trajectory with acceleration and overshoot."""
        payload: Dict[str, Any] = {"x": float(x), "y": float(y)}
        if target_width is not None:
            payload["targetWidth"] = float(target_width)
        res = await self._call("Motion.glideTo", payload)
        return float(res.get("durationMs", 0.0))

    async def tap(self, button: str = "left", click_count: int = 1) -> float:
        """Press and release the mouse button at the current pointer coordinates."""
        res = await self._call("Motion.tap", {"button": button, "clickCount": int(click_count)})
        return float(res.get("durationMs", 0.0))

    async def drag_to(
        self,
        x: float,
        y: float,
        target_width: Optional[float] = None,
        button: str = "left",
    ) -> float:
        """Drag from the current pointer position to (x, y)."""
        payload: Dict[str, Any] = {"x": float(x), "y": float(y), "button": button}
        if target_width is not None:
            payload["targetWidth"] = float(target_width)
        res = await self._call("Motion.dragTo", payload)
        return float(res.get("durationMs", 0.0))

    async def wheel(self, delta_y: float, delta_x: Optional[float] = None) -> float:
        """Scroll under the pointer with platform-accurate wheel/trackpad physics."""
        payload: Dict[str, Any] = {"deltaY": float(delta_y)}
        if delta_x is not None:
            payload["deltaX"] = float(delta_x)
        res = await self._call("Motion.wheel", payload)
        return float(res.get("durationMs", 0.0))

    async def enter_text(self, text: str, allow_typos: bool = False) -> float:
        """Type text key-by-key through Chromium's native keyboard input pipeline."""
        res = await self._call("Motion.enterText", {"text": text, "allowTypos": bool(allow_typos)})
        return float(res.get("durationMs", 0.0))

    async def press_key(self, key: str, modifiers: Optional[List[str]] = None) -> float:
        """Press a single named key (Enter, Tab, ArrowDown, etc.) or character."""
        payload: Dict[str, Any] = {"key": key}
        if modifiers:
            payload["modifiers"] = modifiers
        res = await self._call("Motion.pressKey", payload)
        return float(res.get("durationMs", 0.0))

    async def destroy_pointer(self) -> None:
        """Destroy the virtual pointer session cleanly."""
        await self._call("Motion.destroyPointer")

    # ---- Mobile touch commands ----

    async def touch_tap(
        self,
        x: float,
        y: float,
        target_width: Optional[float] = None,
        tap_count: int = 1,
    ) -> float:
        payload: Dict[str, Any] = {"x": float(x), "y": float(y), "tapCount": int(tap_count)}
        if target_width is not None:
            payload["targetWidth"] = float(target_width)
        res = await self._call("Motion.touchTap", payload)
        return float(res.get("durationMs", 0.0))

    async def touch_swipe(
        self,
        from_x: float,
        from_y: float,
        to_x: float,
        to_y: float,
        flick: Optional[bool] = None,
    ) -> float:
        payload: Dict[str, Any] = {
            "fromX": float(from_x),
            "fromY": float(from_y),
            "toX": float(to_x),
            "toY": float(to_y),
        }
        if flick is not None:
            payload["flick"] = bool(flick)
        res = await self._call("Motion.touchSwipe", payload)
        return float(res.get("durationMs", 0.0))

    async def detach(self) -> None:
        try:
            await self._session.detach()
        except Exception:
            pass
