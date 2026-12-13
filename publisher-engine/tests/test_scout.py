"""Unit tests for publisher-engine AI Niche Scout models, scoring, analyzer, and Hvideo bridge."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

ENGINE_DIR = Path(__file__).resolve().parents[1]
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from scout.analyzer import analyze_with_llm, compute_base_viral_score  # noqa: E402
from scout.crawlers import (  # noqa: E402
    _normalize_douyin_channel_url,
    _normalize_yt_channel_url,
    _open_background_page,
    _wait_for_human_captcha_if_needed,
    _yt_entry_to_candidate,
    set_cdp_window_state,
)
from scout.hvideo_bridge import (  # noqa: E402
    build_hvideo_project_payload,
    ensure_hvideo_running,
    normalize_source_url_key,
    push_candidate_to_hvideo,
)
from core.human_controller import HumanController  # noqa: E402
from core.ui_healer import locate_with_healing  # noqa: E402
from scout.models import (  # noqa: E402
    ScoutCampaign,
    ScoutCandidate,
    canonical_id,
    detect_scout_platform,
    parse_compact_count,
)
from scout.niche_intel import collect_niche_context, normalize_niche_seed, suggest_niche_strategy  # noqa: E402


class ScoutEngineTests(unittest.TestCase):
    def test_parse_compact_count_handles_localized_suffixes(self) -> None:
        self.assertEqual(parse_compact_count(12500), 12500)
        self.assertEqual(parse_compact_count("12.5K"), 12500)
        self.assertEqual(parse_compact_count("1.2M"), 1_200_000)
        self.assertEqual(parse_compact_count("3.4万"), 34_000)
        self.assertEqual(parse_compact_count("5,2 N"), 5200)
        self.assertEqual(parse_compact_count("1,3 Tr"), 1_300_000)
        self.assertEqual(parse_compact_count("1,234,567"), 1_234_567)
        self.assertEqual(parse_compact_count(""), 0)

    def test_detect_platform_and_canonical_id(self) -> None:
        self.assertEqual(detect_scout_platform("https://www.douyin.com/user/MS4wLjAB"), "douyin")
        self.assertEqual(detect_scout_platform("https://www.tiktok.com/@gta/video/74001122334455"), "tiktok")
        self.assertEqual(detect_scout_platform("https://www.youtube.com/shorts/dQw4w9WgXcQ"), "youtube")
        self.assertEqual(detect_scout_platform("https://www.facebook.com/reel/1234567890"), "facebook")
        self.assertEqual(detect_scout_platform("https://www.bilibili.com/video/BV1xx411c7mD"), "bilibili")
        self.assertEqual(
            detect_scout_platform("https://www.xiaohongshu.com/explore/65a1b2c3d4e5f67890abcdef"),
            "xiaohongshu",
        )

        self.assertEqual(canonical_id("youtube", "https://youtu.be/dQw4w9WgXcQ"), "youtube:dQw4w9WgXcQ")
        self.assertEqual(canonical_id("douyin", "https://www.douyin.com/video/739988776655"), "douyin:739988776655")
        self.assertEqual(
            canonical_id("bilibili", "https://www.bilibili.com/video/BV1xx411c7mD?p=1"),
            "bilibili:BV1xx411c7mD",
        )

    def test_compute_base_viral_score_uses_likes_fallback_and_velocity(self) -> None:
        now = time.time()
        hot_douyin = ScoutCandidate(
            id="douyin:123",
            platform="douyin",
            url="https://www.douyin.com/video/123",
            title="Hot Drama",
            views=0,  # Search feed omits play_count
            likes=50_000,
            comments=2_500,
            shares=3_000,
            duration_sec=45.0,
            published_at=now - 6 * 3600,
        )
        compute_base_viral_score(hot_douyin, now_ts=now)
        self.assertGreater(hot_douyin.views_per_hour, 100_000)
        self.assertGreaterEqual(hot_douyin.base_viral_score, 80)
        self.assertEqual(hot_douyin.viral_score, hot_douyin.base_viral_score)

        cold_old = ScoutCandidate(
            id="youtube:cold",
            platform="youtube",
            url="https://www.youtube.com/watch?v=cold",
            title="Old Video",
            views=200,
            likes=2,
            comments=0,
            duration_sec=600.0,
            published_at=now - 240 * 3600,
        )
        compute_base_viral_score(cold_old, now_ts=now)
        self.assertLess(cold_old.base_viral_score, hot_douyin.base_viral_score)

        yt_view_only = ScoutCandidate(
            id="youtube:flat500k",
            platform="youtube",
            url="https://www.youtube.com/watch?v=flat500k",
            title="Viral Bodycam Arrest",
            views=500_000,
            likes=0,
            comments=0,
            duration_sec=65.0,
            age_hours=24.0,
        )
        compute_base_viral_score(yt_view_only, now_ts=now)
        self.assertGreaterEqual(yt_view_only.base_viral_score, 75)

    def test_build_hvideo_project_payload_preserves_niche_and_auto_schedule(self) -> None:
        camp = ScoutCampaign(
            id="camp-gta6",
            name="GTA 6 Leaks",
            niche_preset_id="niche-gta6",
            target_publish_platforms=["tiktok", "youtube", "facebook"],
            auto_schedule_publish=True,
        )
        cand = ScoutCandidate(
            id="youtube:abc999",
            platform="youtube",
            url="https://www.youtube.com/shorts/abc999",
            download_url="https://cdn.example.com/no-wm.mp4",
            title="Original Title",
            ai_title_vi="Bí mật GTA 6 mới lộ",
            ai_hook_vi="Tin sốc vừa rò rỉ!",
            ai_hashtags=["#gta6", "#shorts"],
            viral_score=88,
        )
        payload = build_hvideo_project_payload(cand, camp)
        self.assertEqual(payload["title"], "Bí mật GTA 6 mới lộ")
        self.assertEqual(payload["source_url"], "https://www.youtube.com/shorts/abc999")
        self.assertTrue(payload["auto_start"])
        self.assertTrue(payload["auto_publish"])
        self.assertFalse(payload["asr_config"]["strict_publish_gate"])
        meta = payload["publish_meta"]
        self.assertEqual(meta["niche_id"], "niche-gta6")
        self.assertEqual(meta["scout_campaign_id"], "camp-gta6")
        self.assertEqual(meta["scout_candidate_id"], "youtube:abc999")
        self.assertEqual(meta["source_platform"], "youtube")
        self.assertTrue(meta["auto_schedule"])
        self.assertEqual(meta["target_platforms"], ["tiktok", "facebook"])
        self.assertEqual(meta["direct_video_url"], "https://cdn.example.com/no-wm.mp4")

    def test_avoid_same_platform_repost_filters_matching_source_and_allows_override(self) -> None:
        base_targets = ["tiktok", "youtube", "facebook"]
        camp_avoid = ScoutCampaign(
            id="camp-avoid",
            name="Avoid Test",
            target_publish_platforms=base_targets,
            avoid_same_platform_repost=True,
        )
        yt_cand = ScoutCandidate(
            id="youtube:v1",
            platform="youtube",
            url="https://www.youtube.com/watch?v=v1",
            title="YT clip",
        )
        tk_cand = ScoutCandidate(
            id="tiktok:v2",
            platform="tiktok",
            url="https://www.tiktok.com/@u/video/1234567890",
            title="TK clip",
        )
        dy_cand = ScoutCandidate(
            id="douyin:v3",
            platform="douyin",
            url="https://www.douyin.com/video/7400112233",
            title="DY clip",
        )
        self.assertEqual(
            build_hvideo_project_payload(yt_cand, camp_avoid)["publish_meta"]["target_platforms"],
            ["tiktok", "facebook"],
        )
        self.assertEqual(
            build_hvideo_project_payload(tk_cand, camp_avoid)["publish_meta"]["target_platforms"],
            ["youtube", "facebook"],
        )
        self.assertEqual(
            build_hvideo_project_payload(dy_cand, camp_avoid)["publish_meta"]["target_platforms"],
            ["tiktok", "youtube", "facebook"],
        )

        camp_allow = ScoutCampaign(
            id="camp-allow",
            name="Allow Test",
            target_publish_platforms=base_targets,
            avoid_same_platform_repost=False,
        )
        self.assertEqual(
            build_hvideo_project_payload(yt_cand, camp_allow)["publish_meta"]["target_platforms"],
            ["tiktok", "youtube", "facebook"],
        )

    def test_analyze_with_llm_deterministic_fallback_when_offline(self) -> None:
        now = time.time()
        camp = ScoutCampaign(id="c1", name="Test Niche", min_viral_score=70)
        c1 = ScoutCandidate(
            id="tiktok:1",
            platform="tiktok",
            url="https://www.tiktok.com/@a/video/1",
            title="Viral clip test",
            views=400_000,
            likes=35_000,
            comments=1_200,
            shares=2_000,
            duration_sec=30.0,
            published_at=now - 5 * 3600,
        )
        with patch("scout.analyzer.load_llm_config", return_value={}), patch(
            "scout.analyzer._call_llm_json", return_value=""
        ):
            res = analyze_with_llm([c1], camp)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].ai_title_vi, "Viral clip test")
        self.assertTrue(res[0].ai_hook_vi)
        self.assertEqual(res[0].ai_verdict, "must_make")
        self.assertGreaterEqual(res[0].viral_score, 70)

    def test_niche_intel_normalizes_and_reads_history_watchlist(self) -> None:
        norm, variants = normalize_niche_seed("GTA 06")
        self.assertEqual(norm, "GTA 6")
        self.assertIn("GTA 6", variants)
        self.assertIn("GTA 06", variants)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            page_dir = tmp_path / "page"
            page_dir.mkdir()
            (page_dir / "scoreboard.csv").write_text(
                "post_id,date,time,platform,pillar,format,hook,length_sec,credit\n"
                "tk-1,2026-11-22,19:00,TikTok,Tips,Short,Hidden bar in GTA 6,25,@DubStepZz\n",
                encoding="utf-8",
            )
            (page_dir / "watchlist.md").write_text(
                "- GameV: https://www.youtube.com/@GameV\n",
                encoding="utf-8",
            )
            outbox_dir = tmp_path / "outbox"
            proj_dir = outbox_dir / "project_1"
            proj_dir.mkdir(parents=True)
            (proj_dir / "publish_manifest.json").write_text(
                json.dumps({"title": "GTA 6 Boat Controls", "hook_text": "Dual boat engine", "niche_id": "preset-1"}),
                encoding="utf-8",
            )

            camp = ScoutCampaign(id="c1", name="GTA 06", niche_preset_id="preset-1", platforms=["youtube", "tiktok"])
            ctx = collect_niche_context(
                niche_name="GTA 06",
                profile_name="GTA 06",
                campaign=camp,
                outbox_dir=str(outbox_dir),
                page_dir=str(page_dir),
            )
            self.assertEqual(ctx["seed"], "GTA 6")
            self.assertGreaterEqual(ctx["history_count"], 2)
            self.assertIn("Hidden bar in GTA 6", ctx["posted_hooks"])
            self.assertIn("https://www.youtube.com/@GameV", ctx["known_channels"])
            self.assertIn("https://www.youtube.com/@DubStepZz", ctx["known_channels"])

            mock_trends = {
                "autocomplete_queries": ["gta 6 trailer 2", "gta 6 map leaks"],
                "live_titles": ["GTA 6 Secret Details"],
                "live_channels": [{"name": "Onespot", "url": "https://www.youtube.com/@OnespotGaming"}],
            }
            with patch("scout.niche_intel.probe_live_trends", return_value=mock_trends), patch(
                "scout.niche_intel.load_llm_config", return_value={}
            ), patch("scout.niche_intel._call_llm_json", return_value=""):
                strat = suggest_niche_strategy(
                    campaign=camp,
                    niche_name="GTA 06",
                    profile_name="GTA 06",
                    outbox_dir=str(outbox_dir),
                    page_dir=str(page_dir),
                )
            self.assertEqual(strat["normalized_niche"], "GTA 6")
            self.assertIn("gta 6 trailer 2", strat["keywords"])
            self.assertIn("https://www.youtube.com/@GameV", strat["competitor_channels"])
            self.assertIn("https://www.youtube.com/@OnespotGaming", strat["competitor_channels"])

    def test_us_campaign_payload_sets_english_edge_tts_and_rewrite(self) -> None:
        camp = ScoutCampaign.from_dict(
            {
                "id": "camp-us-tech",
                "name": "US #2 - China Mega-Tech",
                "niche_preset_id": "preset-us-china-megatech",
                "target_lang": "en",
                "platforms": ["douyin", "youtube"],
            }
        )
        self.assertEqual(camp.target_lang, "en")
        cand = ScoutCandidate(
            id="douyin:999",
            platform="douyin",
            url="https://www.douyin.com/video/999",
            title="Heavy tunnel boring machine",
            ai_title_vi="Massive Tunnel Machine Leaves Engineers Speechless",
            ai_hook_vi="Wait until you see this blade spin!",
            ai_hashtags=["#engineering", "#shorts"],
            viral_score=86,
        )
        payload = build_hvideo_project_payload(cand, camp)
        self.assertEqual(payload["tts_engine"], "edge-tts")
        self.assertEqual(payload["asr_config"]["target_lang"], "en")
        self.assertEqual(payload["asr_config"]["tts_engine"], "edge-tts")
        self.assertTrue(payload["asr_config"]["rewrite_script"])
        self.assertEqual(payload["publish_meta"]["target_lang"], "en")

    def test_cdp_window_state_and_interactive_captcha_wait(self) -> None:
        async def _run() -> None:
            cdp_calls: list[tuple[str, dict]] = []

            class FakeCDP:
                async def send(self, method: str, params: dict | None = None):
                    cdp_calls.append((method, params or {}))
                    if method == "Browser.getWindowForTarget":
                        return {"windowId": 42, "bounds": {"windowState": "minimized"}}
                    return {}

                async def detach(self) -> None:
                    return None

            class FakeContext:
                async def new_cdp_session(self, _page):
                    return FakeCDP()

            class FakePage:
                url = "https://www.douyin.com/search/test"

                def is_closed(self) -> bool:
                    return False

                async def bring_to_front(self) -> None:
                    cdp_calls.append(("Page.bringToFront", {}))

            ctx = FakeContext()
            page = FakePage()

            self.assertTrue(await set_cdp_window_state(ctx, page, "minimized"))
            self.assertIn(("Browser.setWindowBounds", {"windowId": 42, "bounds": {"windowState": "minimized"}}), cdp_calls)

            cdp_calls.clear()
            events: list[tuple[str, dict]] = []
            with patch(
                "scout.crawlers._detect_captcha_on_page",
                new=AsyncMock(side_effect=[True, True, False]),
            ), patch("scout.crawlers.asyncio.sleep", new=AsyncMock()), patch(
                "scout.crawlers.emit_event",
                side_effect=lambda kind, **kw: events.append((kind, kw)),
            ):
                res = await _wait_for_human_captcha_if_needed(ctx, page, "douyin", timeout_secs=10)

            self.assertEqual(res, "solved")
            self.assertEqual(events[0][0], "scout_captcha")
            self.assertEqual(events[-1][0], "scout_log")
            self.assertIn(("Browser.setWindowBounds", {"windowId": 42, "bounds": {"windowState": "normal"}}), cdp_calls)
            self.assertIn(("Page.bringToFront", {}), cdp_calls)
            self.assertEqual(
                cdp_calls[-1],
                ("Browser.setWindowBounds", {"windowId": 42, "bounds": {"windowState": "minimized"}}),
            )

            # Verify _open_background_page creates a background target instead of calling context.new_page()
            bg_calls: list[tuple[str, dict]] = []
            p_existing = FakePage()
            p_created = FakePage()

            class FakeCtxWithPages:
                def __init__(self) -> None:
                    self.pages = [p_existing]

                async def new_cdp_session(self, _p):
                    class _Session:
                        async def send(self, method: str, params: dict | None = None):
                            bg_calls.append((method, params or {}))
                            if method == "Target.createTarget":
                                ctx_bg.pages.append(p_created)
                                return {"targetId": "bg-1"}
                            return {}

                        async def detach(self) -> None:
                            return None

                    return _Session()

                async def new_page(self):
                    raise AssertionError("context.new_page should not be called when an existing page is present")

            ctx_bg = FakeCtxWithPages()
            res_page = await _open_background_page(ctx_bg)
            self.assertIs(res_page, p_created)
            self.assertIn(("Target.createTarget", {"url": "about:blank", "background": True}), bg_calls)

        asyncio.run(_run())

    def test_youtube_channel_normalization_and_flat_entry_mapping(self) -> None:
        self.assertEqual(
            _normalize_yt_channel_url("https://www.youtube.com/@LawAndCrime"),
            "https://www.youtube.com/@LawAndCrime/videos",
        )
        self.assertEqual(
            _normalize_yt_channel_url("https://www.youtube.com/channel/UCmOm6WFUyIexKbha8WFjRPg/"),
            "https://www.youtube.com/channel/UCmOm6WFUyIexKbha8WFjRPg/videos",
        )
        self.assertEqual(
            _normalize_yt_channel_url("https://www.youtube.com/@PoliceActivity/shorts"),
            "https://www.youtube.com/@PoliceActivity/shorts",
        )
        cand = _yt_entry_to_candidate(
            {
                "id": "abc123",
                "url": "https://www.youtube.com/watch?v=abc123",
                "title": "Traffic Stop Footage",
                "view_count": 50000,
                "duration": 185,
                "channel": "PoliceActivity",
                "channel_url": "https://www.youtube.com/@PoliceActivity",
                "thumbnails": [{"url": "https://i.ytimg.com/vi/abc123/hq720.jpg"}],
            },
            now=time.time(),
            max_age_hours=168.0,
        )
        self.assertIsNotNone(cand)
        assert cand is not None
        self.assertEqual(cand.views, 50000)
        self.assertEqual(cand.duration_sec, 185.0)
        self.assertEqual(cand.author, "PoliceActivity")
        self.assertEqual(cand.thumbnail_url, "https://i.ytimg.com/vi/abc123/hq720.jpg")

    def test_ensure_hvideo_running_spawns_headless_uvicorn_never_gui(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Hvideo-Portable"
            (root / "runtime" / "python").mkdir(parents=True, exist_ok=True)
            (root / "runtime" / "bin").mkdir(parents=True, exist_ok=True)
            (root / "backend").mkdir(parents=True, exist_ok=True)
            py_exe = root / "runtime" / "python" / "python.exe"
            py_exe.write_bytes(b"")
            (root / "backend" / "main.py").write_text("# app", encoding="utf-8")
            gui_exe = root / "Hvideo.exe"
            gui_exe.write_bytes(b"")

            spawned: list[tuple[list[str], dict[str, object]]] = []
            health_calls = {"n": 0}

            def _fake_health(_url: str) -> dict[str, object]:
                health_calls["n"] += 1
                return {"online": health_calls["n"] >= 2, "url": _url}

            def _fake_popen(cmd, **kwargs):
                spawned.append((list(cmd), dict(kwargs)))
                return object()

            with (
                patch("scout.hvideo_bridge.check_hvideo_health", side_effect=_fake_health),
                patch("scout.hvideo_bridge.subprocess.Popen", side_effect=_fake_popen),
                patch("scout.hvideo_bridge.time.sleep", return_value=None),
            ):
                ok = ensure_hvideo_running("http://127.0.0.1:8788", str(gui_exe), wait_sec=5.0)

            self.assertTrue(ok)
            self.assertEqual(len(spawned), 1)
            cmd, kw = spawned[0]
            self.assertEqual(cmd[0], str(py_exe))
            self.assertIn("uvicorn", cmd)
            self.assertIn("backend.main:app", cmd)
            self.assertNotIn(str(gui_exe), cmd)
            self.assertEqual(kw.get("cwd"), str(root))

    def test_cdp_set_file_input_succeeds_even_if_input_unmounts_after_upload(self) -> None:
        async def _run() -> None:
            cdp_calls: list[tuple[str, dict[str, object] | None]] = []

            class FakeCDP:
                async def send(self, method: str, params: dict[str, object] | None = None):
                    cdp_calls.append((method, params))
                    if method == "DOM.getDocument":
                        return {"root": {"nodeId": 1}}
                    if method == "DOM.querySelector":
                        return {"nodeId": 42}
                    return {}

                async def detach(self) -> None:
                    return None

            class FakeCtx:
                async def new_cdp_session(self, _page):
                    return FakeCDP()

            class FakePage:
                context = FakeCtx()

            class FakeLocator:
                def __init__(self) -> None:
                    self.unmounted = False

                async def wait_for(self, **_kwargs) -> None:
                    return None

                async def evaluate(self, script: str, *_args, **_kwargs):
                    if "setAttribute" in script:
                        self.unmounted = True
                        return None
                    # Simulate React immediately unmounting <input type='file'> after DOM.setFileInputFiles
                    raise RuntimeError("Element detached from DOM")

            ctrl = HumanController("facebook")
            ctrl.page = FakePage()
            loc = FakeLocator()
            ok = await ctrl._set_file_input_via_cdp(loc, r"D:\dummy\video.mp4")
            self.assertTrue(ok)
            self.assertTrue(
                any(
                    m == "DOM.setFileInputFiles" and p == {"nodeId": 42, "files": [r"D:\dummy\video.mp4"]}
                    for m, p in cdp_calls
                )
            )

        asyncio.run(_run())

    def test_ui_healer_self_heals_and_persists_selector_cache(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                cache_path = Path(tmp) / "selector_cache.json"

                class FakeEl:
                    def __init__(self, visible: bool) -> None:
                        self._visible = visible

                    async def is_visible(self) -> bool:
                        return self._visible

                class FakeLoc:
                    def __init__(self, visible: bool) -> None:
                        self._visible = visible

                    async def count(self) -> int:
                        return 1 if self._visible else 0

                    def nth(self, _idx: int) -> FakeEl:
                        return FakeEl(self._visible)

                    @property
                    def first(self) -> FakeEl:
                        return FakeEl(self._visible)

                class FakePage:
                    url = "https://business.facebook.com/latest/reels_composer"

                    def locator(self, sel: str) -> FakeLoc:
                        return FakeLoc(visible=(sel == "[aria-label='Publish Schedule Tab New']"))

                    async def evaluate(self, _script: str, *_args):
                        return [
                            {
                                "tag": "div",
                                "role": "button",
                                "ariaLabel": "Publish Schedule Tab New",
                                "text": "Schedule",
                                "disabled": False,
                            }
                        ]

                page = FakePage()
                with patch(
                    "core.ui_healer._ask_llm_for_selector",
                    return_value=("[aria-label='Publish Schedule Tab New']", "new MBS aria-label"),
                ):
                    loc, healed = await locate_with_healing(
                        page,
                        platform="facebook",
                        action_key="mbs_schedule_tab",
                        selectors=["[role='button']:text-is('Schedule')"],
                        goal_hint="Schedule button",
                        timeout=1200,
                        cache_path=cache_path,
                    )
                self.assertTrue(healed)
                self.assertIsNotNone(loc)
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    cached["facebook:mbs_schedule_tab"]["selector"],
                    "[aria-label='Publish Schedule Tab New']",
                )

                # Second call should resolve immediately from cache without invoking LLM
                with patch("core.ui_healer._ask_llm_for_selector", side_effect=AssertionError("Should use cache")):
                    loc2, used_cache = await locate_with_healing(
                        page,
                        platform="facebook",
                        action_key="mbs_schedule_tab",
                        selectors=["[role='button']:text-is('Schedule')"],
                        goal_hint="Schedule button",
                        timeout=1200,
                        cache_path=cache_path,
                    )
                self.assertTrue(used_cache)
                self.assertIsNotNone(loc2)

        asyncio.run(_run())

    def test_push_candidate_skips_duplicate_by_candidate_id_or_normalized_url(self) -> None:
        self.assertEqual(
            normalize_source_url_key("https://youtu.be/AbCd1234EfG?si=tracking123"),
            "youtube:AbCd1234EfG",
        )
        self.assertEqual(
            normalize_source_url_key("https://www.youtube.com/shorts/AbCd1234EfG?feature=share"),
            "youtube:AbCd1234EfG",
        )

        camp = ScoutCampaign(id="camp-1", name="GTA 6")
        existing_projects = [
            {
                "id": 77,
                "status": "rendering",
                "source_url": "https://youtu.be/AbCd1234EfG?si=abc",
                "publish_meta": {"scout_candidate_id": "youtube:other_id"},
            },
            {
                "id": 88,
                "status": "published",
                "source_url": "https://www.tiktok.com/@news/video/74001122334455",
                "publish_meta": {"scout_candidate_id": "tiktok:74001122334455"},
            },
        ]

        post_calls: list[str] = []

        class FakeResponse:
            def __init__(self, status_code: int, body: dict[str, object]) -> None:
                self.status_code = status_code
                self._body = body

            def json(self) -> dict[str, object]:
                return self._body

            def raise_for_status(self) -> None:
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

        class FakeClient:
            def __init__(self, **_kwargs) -> None:
                pass

            def __enter__(self) -> "FakeClient":
                return self

            def __exit__(self, *_args) -> None:
                return None

            def get(self, url: str, **_kwargs) -> FakeResponse:
                self.last_get = url
                return FakeResponse(200, {"projects": existing_projects})

            def post(self, url: str, **_kwargs) -> FakeResponse:
                post_calls.append(url)
                return FakeResponse(200, {"project": {"id": 999, "status": "queued"}})

        url_dup = ScoutCandidate(
            id="youtube:AbCd1234EfG",
            platform="youtube",
            url="https://www.youtube.com/shorts/AbCd1234EfG?feature=share",
            title="Equivalent YT short",
        )
        cid_dup = ScoutCandidate(
            id="tiktok:74001122334455",
            platform="tiktok",
            url="https://www.tiktok.com/@different_url/video/999999999999",
            title="Matching candidate id",
        )

        with patch("scout.hvideo_bridge.ensure_hvideo_running", return_value=True), patch(
            "scout.hvideo_bridge.httpx.Client", FakeClient
        ):
            res_url = push_candidate_to_hvideo(url_dup, camp)
            res_cid = push_candidate_to_hvideo(cid_dup, camp)

        self.assertEqual(post_calls, [])
        self.assertTrue(res_url.get("_deduplicated"))
        self.assertEqual(res_url.get("id"), 77)
        self.assertTrue(res_cid.get("_deduplicated"))
        self.assertEqual(res_cid.get("id"), 88)

    def test_push_candidate_allows_repush_when_failed_or_forced(self) -> None:
        camp = ScoutCampaign(id="camp-1", name="GTA 6")
        existing_projects = [
            {
                "id": 55,
                "status": "failed",
                "source_url": "https://www.youtube.com/watch?v=FailedVid01",
                "publish_meta": {"scout_candidate_id": "youtube:FailedVid01"},
            },
            {
                "id": 66,
                "status": "rendering",
                "source_url": "https://www.youtube.com/watch?v=ActiveVid02",
                "publish_meta": {"scout_candidate_id": "youtube:ActiveVid02"},
            },
        ]
        post_calls: list[dict[str, object]] = []

        class FakeResponse:
            def __init__(self, status_code: int, body: dict[str, object]) -> None:
                self.status_code = status_code
                self._body = body

            def json(self) -> dict[str, object]:
                return self._body

            def raise_for_status(self) -> None:
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

        class FakeClient:
            def __init__(self, **_kwargs) -> None:
                pass

            def __enter__(self) -> "FakeClient":
                return self

            def __exit__(self, *_args) -> None:
                return None

            def get(self, _url: str, **_kwargs) -> FakeResponse:
                return FakeResponse(200, {"projects": existing_projects})

            def post(self, url: str, json: dict[str, object] | None = None, **_kwargs) -> FakeResponse:
                post_calls.append({"url": url, "json": json or {}})
                return FakeResponse(200, {"project": {"id": 100 + len(post_calls), "status": "queued"}})

        failed_cand = ScoutCandidate(
            id="youtube:FailedVid01",
            platform="youtube",
            url="https://www.youtube.com/watch?v=FailedVid01",
            title="Failed previously",
        )
        active_cand = ScoutCandidate(
            id="youtube:ActiveVid02",
            platform="youtube",
            url="https://www.youtube.com/watch?v=ActiveVid02",
            title="Active force test",
        )

        with patch("scout.hvideo_bridge.ensure_hvideo_running", return_value=True), patch(
            "scout.hvideo_bridge.httpx.Client", FakeClient
        ):
            res_failed = push_candidate_to_hvideo(failed_cand, camp)
            res_forced = push_candidate_to_hvideo(active_cand, camp, force=True)

        self.assertEqual(len(post_calls), 2)
        self.assertFalse(res_failed.get("_deduplicated", False))
        self.assertEqual(res_failed.get("id"), 101)
        self.assertFalse(res_forced.get("_deduplicated", False))
        self.assertEqual(res_forced.get("id"), 102)

    def test_duration_filter_auto_highlight_and_push_guard(self) -> None:
        now = time.time()
        too_long = _yt_entry_to_candidate(
            {
                "id": "long2hr",
                "url": "https://www.youtube.com/watch?v=long2hr",
                "title": "2 Hour Mega Compilation",
                "view_count": 5_000_000,
                "duration": 7470,
            },
            now=now,
            max_age_hours=168.0,
            max_duration_sec=600.0,
        )
        self.assertIsNone(too_long)

        short_ok = _yt_entry_to_candidate(
            {
                "id": "short45s",
                "url": "https://www.youtube.com/shorts/short45s",
                "title": "45s Quick Bodycam",
                "view_count": 250_000,
                "duration": 45,
            },
            now=now,
            max_age_hours=168.0,
            max_duration_sec=600.0,
        )
        self.assertIsNotNone(short_ok)

        camp = ScoutCampaign(id="c-dur", name="US Bodycam", max_duration_sec=600.0)
        cand_ok = ScoutCandidate(
            id="youtube:mid120s",
            platform="youtube",
            url="https://www.youtube.com/watch?v=mid120s",
            title="Mid clip",
            duration_sec=120.0,
        )
        payload = build_hvideo_project_payload(cand_ok, camp)
        vs = payload.get("video_settings") or {}
        self.assertEqual(vs.get("aspect_ratio"), "9:16")
        self.assertTrue(vs.get("highlight_mode"))
        self.assertEqual(vs.get("highlight_min_sec"), 35.0)
        self.assertEqual(vs.get("highlight_max_sec"), 58.0)
        self.assertEqual(vs.get("highlight_trigger_sec"), 65.0)

        oversized = ScoutCandidate(
            id="youtube:toolong99",
            platform="youtube",
            url="https://www.youtube.com/watch?v=toolong99",
            title="2 Hour Compilation",
            duration_sec=7470.0,
        )
        with patch("scout.hvideo_bridge.ensure_hvideo_running") as m_ensure:
            with self.assertRaises(ValueError):
                push_candidate_to_hvideo(oversized, camp)
            m_ensure.assert_not_called()

    def test_douyin_channel_normalization_campaign_defaults_and_vi_phim_ai_payload(self) -> None:
        raw_url = (
            "https://www.douyin.com/user/MS4wLjABAAAAcTVbR4pnk5Nm7fhbDN2l5eXTtfUK4XpZgvVGbbH7o6fQYCTeQYON_Alss1H7uUPH"
            "?from_tab_name=main&vid=7710554030157663523"
        )
        expected_clean = "https://www.douyin.com/user/MS4wLjABAAAAcTVbR4pnk5Nm7fhbDN2l5eXTtfUK4XpZgvVGbbH7o6fQYCTeQYON_Alss1H7uUPH"
        self.assertEqual(_normalize_douyin_channel_url(raw_url), expected_clean)
        self.assertEqual(
            _normalize_douyin_channel_url("https://www.douyin.com/user/MS4wLjABAAAA123/?modal_id=999"),
            "https://www.douyin.com/user/MS4wLjABAAAA123",
        )
        self.assertEqual(
            _normalize_douyin_channel_url("https://www.douyin.com/video/7709093742124223782?x=1"),
            "https://www.douyin.com/video/7709093742124223782?x=1",
        )

        # Compatibility: missing highlight_mode defaults to True
        camp_legacy = ScoutCampaign.from_dict({"id": "c-legacy", "name": "Legacy", "per_source_limit": 200})
        self.assertTrue(camp_legacy.highlight_mode)
        self.assertEqual(camp_legacy.tts_engine, "")
        self.assertEqual(camp_legacy.per_source_limit, 100)

        # Phim AI VN config
        camp_vi = ScoutCampaign.from_dict(
            {
                "id": "camp-vn-phim-ai-04",
                "name": "VN #4 - Phim AI Tiếng Việt",
                "niche_preset_id": "preset-vn-phim-ai-04",
                "target_lang": "vi",
                "highlight_mode": False,
                "tts_engine": "vieneu",
                "per_source_limit": 50,
                "target_publish_platforms": ["tiktok", "facebook", "youtube"],
            }
        )
        self.assertFalse(camp_vi.highlight_mode)
        self.assertEqual(camp_vi.tts_engine, "vieneu")
        self.assertEqual(camp_vi.per_source_limit, 50)

        cand = ScoutCandidate(
            id="douyin:7709093742124223782",
            platform="douyin",
            url="https://www.douyin.com/video/7709093742124223782",
            title="Half Cat & Eight Taels Episode 1",
            duration_sec=180.0,
        )
        vi_payload = build_hvideo_project_payload(cand, camp_vi)
        self.assertEqual(vi_payload.get("tts_engine"), "vieneu")
        vi_vs = vi_payload.get("video_settings") or {}
        self.assertFalse(vi_vs.get("highlight_mode"))
        self.assertEqual(vi_vs.get("background_mode"), "blur")
        vi_asr = vi_payload.get("asr_config") or {}
        self.assertEqual(vi_asr.get("target_lang"), "vi")
        self.assertEqual(vi_asr.get("tts_engine"), "vieneu")
        self.assertTrue(vi_asr.get("separate_vocals"))
        self.assertTrue(vi_asr.get("diarization_enabled"))
        self.assertFalse(vi_asr.get("rewrite_script"))

        # Verify US short-form behavior stays unchanged
        camp_en = ScoutCampaign.from_dict({"id": "c-en", "name": "US #3", "target_lang": "en"})
        en_payload = build_hvideo_project_payload(cand, camp_en)
        self.assertEqual(en_payload.get("tts_engine"), "edge-tts")
        self.assertTrue((en_payload.get("video_settings") or {}).get("highlight_mode"))
        self.assertTrue((en_payload.get("asr_config") or {}).get("rewrite_script"))


if __name__ == "__main__":
    unittest.main()
