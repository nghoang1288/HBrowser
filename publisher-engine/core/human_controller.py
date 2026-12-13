"""Hybrid Patchright + HBrowser ``Motion`` CDP HumanController.

Uses Patchright (stealth-patched Playwright over CDP) for DOM queries and file chooser
attachments, while dispatching mouse movements, scrolling, clicks, and typing through
HBrowser's built-in C++ ``Motion.*`` CDP domain.
"""
from __future__ import annotations

import asyncio
import base64
import json
import random
import sys
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Sequence

from .motion import Motion
from .ui_healer import locate_with_healing


def emit_event(event_type: str, **payload: Any) -> None:
    """Write a single structured JSONL event to stdout for the Tauri Rust host."""
    msg = {"type": event_type, **payload}
    print(json.dumps(msg, ensure_ascii=False), flush=True)


class SecurityGateError(RuntimeError):
    """Raised when a platform displays a login redirect, CAPTCHA, or identity check."""

    def __init__(self, platform: str, reason: str, screenshot_path: Optional[str] = None) -> None:
        super().__init__(reason)
        self.platform = platform
        self.reason = reason
        self.screenshot_path = screenshot_path


class HumanController:
    """Drives a Patchright Page using HBrowser's C++ ``Motion`` input engine."""

    def __init__(self, platform: str = "publisher") -> None:
        self.platform = platform
        self.motion: Optional[Motion] = None
        self.page: Any = None
        self._pointer_ready = False
        self._is_mobile = False
        self.keep_page_open = False

    def log(self, message: str) -> None:
        emit_event("log", platform=self.platform, message=message)

    async def attach(self, page: Any) -> None:
        """Attach a page-scoped ``Motion`` CDP session and create the initial virtual pointer."""
        self.page = page
        self.keep_page_open = False
        try:
            await page.add_init_script(
                """(() => {
                    const muteEl = (el) => {
                        if (el && typeof el.muted === 'boolean') {
                            try { el.muted = true; el.volume = 0; } catch (_) {}
                        }
                    };
                    document.addEventListener('play', (e) => muteEl(e && e.target), true);
                    document.addEventListener('loadedmetadata', (e) => muteEl(e && e.target), true);
                    if (typeof AudioNode === 'function' && AudioNode.prototype && !AudioNode.prototype.__hbMuted) {
                        AudioNode.prototype.__hbMuted = true;
                        const origConnect = AudioNode.prototype.connect;
                        const origDisconnect = AudioNode.prototype.disconnect;
                        const silentDestMap = typeof WeakMap === 'function' ? new WeakMap() : null;
                        const isLiveDest = (dest, ctx) => {
                            if (!ctx || !dest || dest !== ctx.destination) return false;
                            if (typeof OfflineAudioContext === 'function' && ctx instanceof OfflineAudioContext) return false;
                            return true;
                        };
                        const getSilentGain = (ctx) => {
                            if (!silentDestMap) return null;
                            let g = silentDestMap.get(ctx);
                            if (!g) {
                                g = ctx.createGain();
                                g.gain.value = 0;
                                origConnect.call(g, ctx.destination);
                                silentDestMap.set(ctx, g);
                            }
                            return g;
                        };
                        AudioNode.prototype.connect = function(dest, ...rest) {
                            try {
                                const ctx = this && this.context;
                                if (isLiveDest(dest, ctx)) {
                                    const g = getSilentGain(ctx);
                                    if (g) {
                                        origConnect.call(this, g, ...rest);
                                        return dest;
                                    }
                                }
                            } catch (_) {}
                            return origConnect.call(this, dest, ...rest);
                        };
                        AudioNode.prototype.disconnect = function(dest, ...rest) {
                            try {
                                const ctx = this && this.context;
                                if (isLiveDest(dest, ctx) && silentDestMap) {
                                    const g = silentDestMap.get(ctx);
                                    if (g) return origDisconnect.call(this, g, ...rest);
                                }
                            } catch (_) {}
                            return origDisconnect.call(this, dest, ...rest);
                        };
                    }
                })();"""
            )
        except Exception:
            pass
        self.motion = await Motion.attach(page)
        self._pointer_ready = False

        # Detect whether this profile claims a touchscreen/mobile device (pointer commands are refused on mobile profiles).
        try:
            max_touch = await page.evaluate("() => navigator.maxTouchPoints || 0")
            has_coarse = await page.evaluate("() => window.matchMedia && window.matchMedia('(pointer: coarse)').matches")
            self._is_mobile = bool(max_touch and int(max_touch) > 0 and has_coarse)
        except Exception:
            self._is_mobile = False

        await self._ensure_pointer()

    async def _ensure_pointer(self) -> None:
        if not self.motion or self._is_mobile or self._pointer_ready:
            return
        try:
            await self.motion.create_pointer(
                x=random.randint(45, 160),
                y=random.randint(45, 160),
            )
            self._pointer_ready = True
        except Exception as exc:
            # If the profile turns out to be mobile or pointer already exists, handle gracefully.
            if "touch" in str(exc).lower() or "mobile" in str(exc).lower():
                self._is_mobile = True
            else:
                self._pointer_ready = True

    async def close(self, close_page: bool = True) -> None:
        """Detach Motion CDP and close automation tab unless preview, gate, or last tab."""
        if self.motion:
            if self._pointer_ready and not self._is_mobile:
                try:
                    await self.motion.destroy_pointer()
                except Exception:
                    pass
            try:
                await self.motion.detach()
            except Exception:
                pass
            self.motion = None
            self._pointer_ready = False

        page = self.page
        if close_page and not self.keep_page_open and page is not None:
            try:
                await page.evaluate(
                    """() => {
                        window.onbeforeunload = null;
                        for (const m of document.querySelectorAll('video, audio')) {
                            try { m.muted = true; m.volume = 0; m.pause(); } catch (_) {}
                        }
                    }"""
                )
            except Exception:
                pass
            try:
                is_closed = bool(page.is_closed()) if callable(getattr(page, "is_closed", None)) else False
                ctx_pages = getattr(getattr(page, "context", None), "pages", None)
                if not is_closed and (ctx_pages is None or len(ctx_pages) > 1):
                    await page.close(run_before_unload=False)
            except Exception:
                pass
        self.page = None

    async def pause(self, min_s: float = 0.25, max_s: float = 0.65) -> None:
        await asyncio.sleep(random.uniform(min_s, max_s))

    async def safe_screenshot(
        self,
        path: Optional[Path],
        *,
        full_page: bool = False,
        timeout: int = 10000,
    ) -> str:
        """Capture a viewport screenshot without stalling on video/font compositing or crashing publishes."""
        if path is None or self.page is None:
            return ""
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            await self.page.screenshot(path=str(path), full_page=full_page, timeout=timeout)
            return str(path)
        except Exception as first_exc:
            cdp = None
            try:
                cdp = await self.page.context.new_cdp_session(self.page)
                res = await asyncio.wait_for(
                    cdp.send("Page.captureScreenshot", {"format": "png", "fromSurface": True}),
                    timeout=6.0,
                )
                data = res.get("data") if isinstance(res, dict) else None
                if data:
                    path.write_bytes(base64.b64decode(data))
                    return str(path)
            except Exception as cdp_exc:
                self.log(f"Bỏ qua lỗi chụp ảnh màn hình (Playwright: {first_exc} | CDP: {cdp_exc})")
            finally:
                if cdp is not None:
                    try:
                        await cdp.detach()
                    except Exception:
                        pass
        return ""

    async def human_scroll_into_view(self, locator: Any) -> None:
        """Scroll element into the viewport using real wheel/swipe motion before fallback."""
        page = self.page
        try:
            vp = await page.evaluate("() => ({ w: window.innerWidth, h: window.innerHeight })")
            vh = float(vp.get("h") or 800)
            box = await locator.bounding_box()
            if box is None:
                await locator.scroll_into_view_if_needed()
                return

            # Scroll in natural wheel steps if outside the central 70% of the viewport.
            steps = 0
            while steps < 8 and (box["y"] < 60 or box["y"] + box["height"] > vh - 60):
                delta = 260.0 if box["y"] > vh - 60 else -260.0
                if self.motion and not self._is_mobile:
                    await self.motion.wheel(delta)
                elif self.motion and self._is_mobile:
                    await self.motion.touch_swipe(200, 500, 200, 500 - delta * 0.8, flick=False)
                else:
                    await page.mouse.wheel(0, delta)
                await self.pause(0.15, 0.35)
                box = await locator.bounding_box()
                if box is None:
                    break
                steps += 1

            # Check viewport bounds AND nested overflow scroll containers (e.g. YouTube Studio modal body).
            clipped = False
            try:
                clipped = bool(
                    await locator.evaluate(
                        """el => {
                            const er = el.getBoundingClientRect();
                            if (!er || er.width <= 0 || er.height <= 0) return true;
                            const vh = window.innerHeight || 800;
                            if (er.top < 20 || er.bottom > vh - 20) return true;
                            let p = el.parentElement;
                            while (p && p !== document.body) {
                                const st = getComputedStyle(p);
                                if ((st.overflowY === 'auto' || st.overflowY === 'scroll' || st.overflowY === 'overlay') && p.scrollHeight > p.clientHeight + 2) {
                                    const pr = p.getBoundingClientRect();
                                    if (er.top < pr.top + 8 || er.bottom > pr.bottom - 8) return true;
                                }
                                p = p.parentElement;
                            }
                            return false;
                        }"""
                    )
                )
            except Exception:
                clipped = False

            if box is None or box["y"] < 20 or box["y"] + box["height"] > vh - 20 or clipped:
                try:
                    await locator.evaluate(
                        "el => el.scrollIntoView({block:'center', inline:'center', behavior:'instant'})"
                    )
                except Exception:
                    await locator.scroll_into_view_if_needed()
                await self.pause(0.15, 0.3)
        except Exception:
            try:
                await locator.scroll_into_view_if_needed()
            except Exception:
                pass

    async def human_click(self, locator: Any, timeout: int = 15000, description: str = "") -> None:
        """Move pointer with Fitts's law (Motion.glideTo) and click (Motion.tap)."""
        await locator.wait_for(state="visible", timeout=timeout)
        await self.human_scroll_into_view(locator)
        await self.pause(0.12, 0.3)

        box = await locator.bounding_box()
        if not box or box["width"] <= 0 or box["height"] <= 0:
            await locator.evaluate("el => { el.scrollIntoView({block:'center', inline:'center'}); el.click(); }")
            return

        # Pick a realistic target point slightly off dead-center inside the safe inner 50% of the element.
        jitter_x = random.uniform(-0.22, 0.22) * box["width"]
        jitter_y = random.uniform(-0.22, 0.22) * box["height"]
        tx = box["x"] + box["width"] / 2.0 + jitter_x
        ty = box["y"] + box["height"] / 2.0 + jitter_y
        target_w = max(16.0, float(box["width"]))

        if description:
            self.log(f"Motion click -> {description}")

        if self.motion:
            try:
                if self._is_mobile:
                    await self.motion.touch_tap(tx, ty, target_width=max(24.0, target_w))
                else:
                    await self._ensure_pointer()
                    await self.motion.glide_to(tx, ty, target_width=target_w)
                    await self.pause(0.05, 0.16)
                    await self.motion.tap()
                return
            except Exception as exc:
                # Re-attach pointer once if navigation reset the session; otherwise fall back safely.
                self.log(f"Motion fallback ({exc}) -> DOM click")

        try:
            await locator.click(timeout=5000)
        except Exception:
            await locator.evaluate("el => { el.scrollIntoView({block:'center', inline:'center'}); el.click(); }")

    async def _type_segment(self, segment: str, locator: Any = None) -> None:
        """Type a single line segment via Motion.enterText, splitting non-BMP emojis safely."""
        if not segment:
            return
        if not self.motion:
            await self.page.keyboard.type(segment, delay=random.randint(18, 42))
            return

        # Split BMP characters (typed via C++ Motion.enterText) vs supplementary emojis (inserted safely).
        buf: list[str] = []
        for ch in segment:
            if ord(ch) <= 0xFFFF:
                buf.append(ch)
            else:
                if buf:
                    txt = "".join(buf)
                    buf.clear()
                    await self._enter_bmp_chunk(txt, locator=locator)
                await self.page.keyboard.insert_text(ch)
                await asyncio.sleep(random.uniform(0.05, 0.12))
        if buf:
            await self._enter_bmp_chunk("".join(buf), locator=locator)

    async def _enter_bmp_chunk(self, text: str, locator: Any = None) -> None:
        assert self.motion is not None
        # Split long paragraphs into smaller chunks so CDP call timeouts never fire.
        chunk_size = 75
        for i in range(0, len(text), chunk_size):
            part = text[i : i + chunk_size]
            before_txt: str | None = None
            if locator is not None:
                try:
                    raw_before = await locator.evaluate(
                        "el => (el.value ?? el.innerText ?? el.textContent ?? '')"
                    )
                    before_txt = str(raw_before or "")
                except Exception:
                    before_txt = None
            try:
                await self.motion.enter_text(part, allow_typos=False)
            except Exception:
                inserted_via_motion = False
                missing_suffix: str | None = None
                if locator is not None and before_txt is not None:
                    try:
                        raw_after = await locator.evaluate(
                            "el => (el.value ?? el.innerText ?? el.textContent ?? '')"
                        )
                        after_txt = str(raw_after or "")
                        added = after_txt[len(before_txt):] if after_txt.startswith(before_txt) else after_txt
                        if part in added or added.endswith(part):
                            inserted_via_motion = True
                        elif added and part.startswith(added):
                            missing_suffix = part[len(added):]
                        elif len(after_txt) > len(before_txt):
                            inserted_via_motion = True
                    except Exception:
                        pass
                if not inserted_via_motion:
                    await self.page.keyboard.insert_text(missing_suffix if missing_suffix is not None else part)
            await asyncio.sleep(random.uniform(0.06, 0.22))

    async def human_type(
        self,
        locator: Any,
        text: str,
        clear_first: bool = True,
        description: str = "",
    ) -> None:
        """Focus input via Motion click and type line-by-line via Motion.enterText."""
        await self.human_click(locator, description=description or "text field")
        await self.pause(0.15, 0.35)

        if clear_first:
            await self.page.keyboard.press("Control+A")
            await asyncio.sleep(random.uniform(0.06, 0.14))
            await self.page.keyboard.press("Backspace")
            await self.pause(0.12, 0.28)

        if description:
            self.log(f"Motion type -> {description} ({len(text)} chars)")

        lines = text.splitlines()
        for idx, line in enumerate(lines):
            if line:
                await self._type_segment(line, locator=locator)
            if idx < len(lines) - 1:
                if self.motion:
                    try:
                        await self.motion.press_key("Enter")
                    except Exception:
                        await self.page.keyboard.press("Enter")
                else:
                    await self.page.keyboard.press("Enter")
                await asyncio.sleep(random.uniform(0.08, 0.22))

        # Ensure reactive frameworks (Polymer / Lexical / Draft.js) observe input events.
        try:
            await locator.evaluate("el => el.dispatchEvent(new Event('input', { bubbles: true, composed: true }))")
        except Exception:
            pass
        await self.pause(0.25, 0.5)

    async def smart_locate(
        self,
        action_key: str,
        selectors: Sequence[str],
        goal_hint: str,
        *,
        timeout: float = 15000,
        require_visible: bool = True,
        cache_path: Path | None = None,
    ) -> Any:
        """Locate element with multi-selector fallback, persistent cache, and AI DOM Self-Healing."""
        loc, _healed = await locate_with_healing(
            self.page,
            platform=self.platform,
            action_key=action_key,
            selectors=selectors,
            goal_hint=goal_hint,
            timeout=timeout,
            require_visible=require_visible,
            cache_path=cache_path,
            log_fn=self.log,
        )
        return loc

    async def _set_file_input_via_cdp(self, target_loc: Any, fpath: str) -> bool:
        """Attach a local file path directly via CDP DOM.setFileInputFiles (avoids 30s IPC timeouts)."""
        if not self.page:
            return False
        uid = f"hb-{uuid.uuid4().hex[:12]}"
        cdp = None
        try:
            await target_loc.wait_for(state="attached", timeout=8000)
            await target_loc.evaluate(
                "(el, idVal) => el.setAttribute('data-hb-upload-id', idVal)",
                uid,
                timeout=4000,
            )
            cdp = await self.page.context.new_cdp_session(self.page)
            await cdp.send("DOM.enable")
            doc = await cdp.send("DOM.getDocument", {"depth": 0})
            root_id = int((doc.get("root") or {}).get("nodeId") or 0)
            selector = f"input[data-hb-upload-id='{uid}']"
            node_id = 0
            if root_id > 0:
                res = await cdp.send("DOM.querySelector", {"nodeId": root_id, "selector": selector})
                node_id = int(res.get("nodeId") or 0)
            if node_id <= 0:
                search = await cdp.send(
                    "DOM.performSearch",
                    {"query": selector, "includeUserAgentShadowDOM": True},
                )
                sid = search.get("searchId")
                if sid:
                    try:
                        sr = await cdp.send("DOM.getSearchResults", {"searchId": sid, "fromIndex": 0, "toIndex": 1})
                        nids = sr.get("nodeIds") or []
                        if nids:
                            node_id = int(nids[0])
                    finally:
                        try:
                            await cdp.send("DOM.discardSearchResults", {"searchId": sid})
                        except Exception:
                            pass
            if node_id <= 0:
                return False
            await cdp.send("DOM.setFileInputFiles", {"nodeId": node_id, "files": [fpath]})
            # Do not re-evaluate target_loc after DOM.setFileInputFiles: React may unmount <input> immediately on upload start.
            self.log(f"Đã nạp file tức thì qua CDP: {Path(fpath).name}")
            return True
        except Exception as exc:
            self.log(f"CDP upload fallback ({exc}) -> Playwright set_input_files")
        finally:
            try:
                await target_loc.evaluate(
                    "el => el.removeAttribute('data-hb-upload-id')",
                    timeout=1500,
                )
            except Exception:
                pass
            if cdp is not None:
                try:
                    await cdp.detach()
                except Exception:
                    pass
        return False

    async def upload_via_cdp_file_chooser(
        self,
        trigger_fn: Callable[[], Awaitable[Any]],
        file_path: str | Path,
        timeout: float = 15.0,
    ) -> bool:
        """Intercept a file chooser dialog via CDP and attach local file of any size (>50 MB OK)."""
        if self.page is None:
            return False
        fpath = str(Path(file_path).resolve())
        cdp = None
        intercept_enabled = False
        opened = asyncio.Event()
        chooser_payload: dict[str, Any] = {}

        def _on_chooser(params: Any) -> None:
            if isinstance(params, dict):
                chooser_payload.update(params)
            opened.set()

        try:
            cdp = await self.page.context.new_cdp_session(self.page)
            cdp.on("Page.fileChooserOpened", _on_chooser)
            await cdp.send("Page.enable")
            await cdp.send("DOM.enable")
            await cdp.send("Page.setInterceptFileChooserDialog", {"enabled": True})
            intercept_enabled = True

            await trigger_fn()
            try:
                await asyncio.wait_for(opened.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                self.log(f"CDP file chooser timeout sau {timeout:.0f}s cho {Path(fpath).name}")
                return False

            backend_node_id = int(chooser_payload.get("backendNodeId") or 0)
            if backend_node_id > 0:
                await cdp.send(
                    "DOM.setFileInputFiles",
                    {"backendNodeId": backend_node_id, "files": [fpath]},
                )
                self.log(f"Đã nạp file tức thì qua CDP file chooser: {Path(fpath).name}")
                return True

            self.log("CDP fileChooserOpened thiếu backendNodeId -> thử DOM fallback")
            return False
        except Exception as exc:
            self.log(f"CDP file chooser fallback ({exc}) -> Playwright expect_file_chooser")
            return False
        finally:
            if cdp is not None:
                if intercept_enabled:
                    try:
                        await cdp.send("Page.setInterceptFileChooserDialog", {"enabled": False})
                    except Exception:
                        pass
                try:
                    await cdp.detach()
                except Exception:
                    pass

    async def human_upload_file(
        self,
        file_input_locator: Any,
        file_path: str | Path,
        fallback_button_locator: Any = None,
    ) -> None:
        """Attach a video or thumbnail file cleanly without triggering automation flags."""
        fpath = str(Path(file_path).resolve())
        self.log(f"Attaching media file: {Path(fpath).name}")
        if await file_input_locator.count() > 0:
            target = file_input_locator.first
            if await self._set_file_input_via_cdp(target, fpath):
                return
            await target.set_input_files(fpath, timeout=180000)
            return
        if self.page is not None:
            for fr in getattr(self.page, "frames", [])[1:]:
                try:
                    f_in = fr.locator("input[type='file'][accept*='video'], input[type='file']")
                    if await f_in.count() > 0:
                        await f_in.first.set_input_files(fpath, timeout=180000)
                        return
                except Exception:
                    continue
        if fallback_button_locator is not None and await fallback_button_locator.count() > 0:
            async def _trigger_picker() -> None:
                await self.human_click(fallback_button_locator.first, description="file upload trigger")

            if await self.upload_via_cdp_file_chooser(_trigger_picker, fpath):
                return
            async with self.page.expect_file_chooser(timeout=15000) as fc_info:
                await _trigger_picker()
            fc = await fc_info.value
            await fc.set_files(fpath, timeout=180000)
            return
        raise RuntimeError(f"Could not find file input to upload {Path(fpath).name}")

    async def check_security_gate(
        self,
        screenshot_path: Optional[Path] = None,
        extra_login_markers: tuple[str, ...] = (),
    ) -> Optional[str]:
        """Detect login redirects or CAPTCHA / identity verification walls.

        Never solves or bypasses CAPTCHAs or verification challenges.
        Returns a descriptive reason string if blocked, else None.
        """
        page = self.page
        url = (page.url or "").lower()
        login_patterns = (
            "/login",
            "accounts.google.com",
            "/checkpoint",
            "/two_step_verification",
            "/two_step",
            "/challenge",
            "/i/flow/login",
        ) + extra_login_markers
        for pat in login_patterns:
            if pat in url:
                self.keep_page_open = True
                reason = f"Cần đăng nhập hoặc xác minh thủ công ({page.url}). Vui lòng xử lý trực tiếp trên cửa sổ trình duyệt."
                if screenshot_path:
                    await self.safe_screenshot(screenshot_path, full_page=False, timeout=8000)
                return reason

        reason = await page.evaluate(
            """() => {
                const txt = (document.body?.innerText || '').toLowerCase();
                const captcha = document.querySelector(
                    '[id*="captcha" i], [class*="captcha" i], iframe[src*="captcha" i], .secsdk-captcha-wrapper, #captcha-verify-image, iframe[title*="recaptcha" i]'
                );
                if (captcha && captcha.offsetParent !== null) {
                    return 'Phát hiện CAPTCHA / Verify — vui lòng hoàn thành thủ công trên trình duyệt.';
                }
                const phrases = [
                    'verify to continue',
                    'drag the slider',
                    'select 2 objects',
                    "verify it's you",
                    'unusual traffic',
                    'verify your identity',
                    'security check',
                    'confirm your identity',
                    'xác nhận danh tính',
                    'kiểm tra bảo mật',
                    'mã bảo mật',
                    'temporarily blocked',
                    'tạm thời bị chặn',
                    'nhập mã xác nhận',
                    'confirm you are human',
                    'enter the code',
                    'đăng nhập hoặc đăng ký threads',
                    'log in or sign up for threads',
                ];
                for (const p of phrases) {
                    if (txt.includes(p)) {
                        return `Phát hiện yêu cầu xác minh (${p}) — vui lòng xử lý thủ công trên trình duyệt.`;
                    }
                }
                return null;
            }"""
        )
        if reason:
            self.keep_page_open = True
            if screenshot_path:
                await self.safe_screenshot(screenshot_path, full_page=False, timeout=8000)
        return reason
