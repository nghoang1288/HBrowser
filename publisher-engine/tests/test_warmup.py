"""Unit tests for the Profile Warm-up & Niche Feed Browsing plugin/skill + Local LLM engine."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

ENGINE_DIR = Path(__file__).resolve().parents[1]
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from warmup.behavior import sample_dwell_sec  # noqa: E402
from warmup.llm_brain import (  # noqa: E402
    _call_chat_json,
    decide_post_action,
    ensure_bonsai_server,
    list_local_models,
    resolve_bonsai_runtime,
    stop_bonsai_server,
    test_local_llm,
)
from warmup.models import ActionDecision, FeedItem, LlmBrainConfig, WarmupPlan  # noqa: E402
from warmup.registry import SkillRegistry  # noqa: E402
from warmup.runner import (  # noqa: E402
    _filter_learned_keywords,
    _resolve_niche_language_and_keywords,
    push_warmup_idea_to_hvideo,
)
from warmup.relevance import (  # noqa: E402
    WarmupHistoryStore,
    evaluate_item,
    is_ad_text,
    normalize_text,
    score_deterministic,
)


class _FakeLocator:
    def __init__(self, *, count: int = 1, active_like: bool = False) -> None:
        self._count = count
        self._active_like = active_like

    @property
    def first(self) -> "_FakeLocator":
        return self

    def locator(self, _sel: str) -> "_FakeLocator":
        return self

    async def count(self) -> int:
        return self._count

    async def evaluate(self, _script: str) -> bool:
        return self._active_like


class WarmupEngineTests(unittest.TestCase):
    def test_vietnamese_normalization_and_ad_filtering(self) -> None:
        self.assertEqual(normalize_text("Đường Đua Tốc Độ #GTA6"), "duong dua toc do #gta6")
        self.assertTrue(is_ad_text("Bài viết Được tài trợ bởi Shop XYZ"))
        self.assertTrue(is_ad_text("Sponsored post · Buy now"))
        self.assertFalse(is_ad_text("Top 5 mẹo lái xe an toàn ban đêm"))

    def test_deterministic_scoring_include_exclude_and_ads(self) -> None:
        plan = WarmupPlan.from_dict(
            {
                "id": "p1",
                "name": "GTA 6 Clips",
                "profile_id": "prof-1",
                "include_keywords": ["GTA 6", "Vice City", "Rockstar Games"],
                "exclude_keywords": ["bán hàng", "shopee", "crypto"],
                "seed_queries": ["GTA 6 trailer"],
                "min_relevance_score": 60,
                "llm": {"enabled": False},
            }
        )

        ad_item = FeedItem(
            item_id="fb:ad1",
            platform="facebook",
            text="GTA 6 giảm giá sốc tại Shopee",
            is_sponsored=True,
        )
        d_ad = score_deterministic(ad_item, plan)
        self.assertEqual(d_ad.score, 0)
        self.assertEqual(d_ad.source, "ad_filter")
        self.assertFalse(d_ad.should_like)

        ex_item = FeedItem(
            item_id="fb:ex1",
            platform="facebook",
            text="Review phụ kiện gaming GTA 6 bán hàng trên Shopee",
        )
        d_ex = score_deterministic(ex_item, plan)
        self.assertEqual(d_ex.score, 0)
        self.assertFalse(d_ex.relevant)

        hit_item = FeedItem(
            item_id="tt:hit1",
            platform="tiktok",
            text="Bí mật mới trong bản đồ Vice City của GTA 6 từ Rockstar Games!",
            hashtags=["#gta6", "#vicecity"],
            is_video=True,
            video_duration_sec=32.0,
        )
        d_hit = score_deterministic(hit_item, plan)
        self.assertTrue(d_hit.relevant)
        self.assertGreaterEqual(d_hit.score, 75)
        self.assertTrue(d_hit.should_like)

    def test_plan_safety_clamps(self) -> None:
        plan = WarmupPlan.from_dict(
            {
                "id": "p_clamp",
                "name": "Extreme",
                "profile_id": "p1",
                "max_likes_per_platform": 999,
                "daily_like_cap_per_platform": 500,
                "like_probability": 2.5,
                "min_watch_sec": 1.0,
                "max_watch_sec": 999.0,
                "browse_mode": "invalid_mode",
            }
        )
        self.assertEqual(plan.max_likes_per_platform, 15)
        self.assertEqual(plan.daily_like_cap_per_platform, 40)
        self.assertEqual(plan.like_probability, 0.9)
        self.assertEqual(plan.min_watch_sec, 4.0)
        self.assertEqual(plan.max_watch_sec, 120.0)
        self.assertEqual(plan.browse_mode, "mixed")

    def test_sample_dwell_clamps_video_and_skim(self) -> None:
        plan = WarmupPlan.from_dict({"id": "p1", "name": "N", "profile_id": "p", "min_watch_sec": 12, "max_watch_sec": 45})
        vid = FeedItem(item_id="t:1", platform="tiktok", is_video=True, video_duration_sec=40.0)

        skim = ActionDecision(relevant=False, score=15, watch_ratio=0.2)
        for _ in range(15):
            d = sample_dwell_sec(skim, vid, plan)
            self.assertGreaterEqual(d, 1.4)
            self.assertLessEqual(d, 4.2)

        match = ActionDecision(relevant=True, score=88, watch_ratio=0.75)
        for _ in range(15):
            d = sample_dwell_sec(match, vid, plan)
            self.assertGreaterEqual(d, 12.0)
            self.assertLessEqual(d, 51.0)

    def test_history_store_dedup_rolling_and_daily_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hp = Path(tmp) / "warmup_history.json"
            store = WarmupHistoryStore(hp)
            self.assertFalse(store.has_seen("p1", "facebook", "fb:100"))
            store.mark_seen("p1", "facebook", "fb:100")
            store.increment_daily("p1", "facebook", viewed=3, watched_videos=2, matched=2, liked=1)
            store.save()

            reloaded = WarmupHistoryStore(hp)
            self.assertTrue(reloaded.has_seen("p1", "facebook", "fb:100"))
            day = reloaded.get_daily_stats("p1", "facebook")
            self.assertEqual(day["viewed"], 3)
            self.assertEqual(day["watched_videos"], 2)
            self.assertEqual(day["liked"], 1)

    def test_local_llm_brain_ollama_parse_and_offline_fallback(self) -> None:
        plan = WarmupPlan.from_dict(
            {
                "id": "p_llm",
                "name": "AI Tech",
                "profile_id": "p1",
                "include_keywords": ["AI", "LLM"],
                "niche_description": "Local AI models and GPU hardware",
                "llm": {
                    "enabled": True,
                    "provider": "ollama",
                    "base_url": "http://127.0.0.1:11434",
                    "model": "qwen2.5:7b",
                    "decision_mode": "hybrid",
                },
            }
        )
        item = FeedItem(
            item_id="th:1",
            platform="threads",
            text="Running Qwen 2.5 14B locally on RTX 4090 with llama.cpp",
            is_video=False,
        )

        with patch(
            "warmup.llm_brain._call_chat_json",
            return_value='<think>checking</think>\n```json\n{"relevant": true, "score": 91, "watch_ratio": 0.85, "should_like": true, "expand_caption": false, "reason": "Matches local AI hardware"}\n```',
        ):
            dec = evaluate_item(item, plan)
            self.assertEqual(dec.source, "local_llm")
            self.assertTrue(dec.relevant)
            self.assertEqual(dec.score, 91)
            self.assertTrue(dec.should_like)

        # Offline fallback to deterministic scorer
        with patch("warmup.llm_brain._call_chat_json", side_effect=RuntimeError("connection refused")):
            dec_fb = evaluate_item(item, plan)
            self.assertEqual(dec_fb.source, "rules")

    def test_local_llm_test_and_models_discovery(self) -> None:
        cfg = LlmBrainConfig(enabled=True, provider="ollama", base_url="http://127.0.0.1:11434", model="qwen3:8b")
        fake_tags = MagicMock()
        fake_tags.json.return_value = {"models": [{"name": "qwen3:8b"}, {"name": "llama3.1:8b"}]}
        fake_tags.raise_for_status.return_value = None

        fake_chat = MagicMock()
        fake_chat.json.return_value = {"message": {"content": '{"ok": true}'}}
        fake_chat.raise_for_status.return_value = None

        with patch("warmup.llm_brain.httpx.Client") as mock_client_cls:
            inst = mock_client_cls.return_value.__enter__.return_value
            inst.get.return_value = fake_tags
            inst.post.return_value = fake_chat
            models = list_local_models(cfg)
            self.assertEqual(models, ["qwen3:8b", "llama3.1:8b"])
            res = test_local_llm(cfg)
            self.assertTrue(res["ok"])
            self.assertEqual(res["model"], "qwen3:8b")

    def test_bonsai_local_default_and_health_reuse(self) -> None:
        cfg = LlmBrainConfig.from_dict({})
        self.assertEqual(cfg.provider, "bonsai_local")
        self.assertEqual(cfg.model, "default")
        self.assertEqual(cfg.base_url, "http://127.0.0.1:11435/v1")

        fake_health = MagicMock()
        fake_health.status_code = 200
        with patch("warmup.llm_brain.httpx.Client") as mock_client_cls:
            inst = mock_client_cls.return_value.__enter__.return_value
            inst.get.return_value = fake_health
            api_base = ensure_bonsai_server("http://127.0.0.1:11435/v1")
            self.assertEqual(api_base, "http://127.0.0.1:11435/v1")

        # Verify default config sends "model": "default" to http://127.0.0.1:11435/v1/chat/completions
        fake_chat = MagicMock(status_code=200)
        fake_chat.json.return_value = {"choices": [{"message": {"content": '{"ok": true}'}}]}
        idle_hllm = {"status": "ok", "service": "HLLM", "llm_state": "idle", "vram_leased": False}
        with patch("warmup.llm_brain._probe_hllm_health", return_value=idle_hllm), \
             patch("warmup.llm_brain.httpx.Client") as mock_client_cls:
            inst = mock_client_cls.return_value.__enter__.return_value
            inst.post.return_value = fake_chat
            out = _call_chat_json(cfg, "ping")
            self.assertEqual(out, '{"ok": true}')
            inst.post.assert_called_once()
            self.assertEqual(inst.post.call_args.args[0], "http://127.0.0.1:11435/v1/chat/completions")
            self.assertEqual(inst.post.call_args.kwargs["json"]["model"], "default")

        # Verify resolve_bonsai_runtime handles non-existent path cleanly
        b_bin, b_gguf = resolve_bonsai_runtime(hvideo_exe_path=r"C:\nonexistent\Hvideo.exe")
        self.assertTrue(b_bin is None or b_bin.is_file())
        self.assertTrue(b_gguf is None or b_gguf.is_file())

    def test_bonsai_waits_on_503_without_spawning(self) -> None:
        responses = [MagicMock(status_code=503), MagicMock(status_code=503), MagicMock(status_code=200)]
        with tempfile.TemporaryDirectory() as tmp:
            with patch("warmup.llm_brain._bonsai_state_dir", return_value=Path(tmp)), \
                 patch("warmup.llm_brain._probe_hllm_health", return_value=None), \
                 patch("warmup.llm_brain.resolve_hllm_exe", return_value=None), \
                 patch("warmup.llm_brain.httpx.Client") as mock_client_cls, \
                 patch("warmup.llm_brain.subprocess.Popen") as mock_popen, \
                 patch("warmup.llm_brain.time.sleep", return_value=None):
                inst = mock_client_cls.return_value.__enter__.return_value
                inst.get.side_effect = responses
                api_base = ensure_bonsai_server("http://127.0.0.1:11491/v1", timeout=5.0)
                self.assertEqual(api_base, "http://127.0.0.1:11491/v1")
                mock_popen.assert_not_called()

    def test_bonsai_reuses_already_running_pid_without_spawning(self) -> None:
        statuses = [None, None, None, 200]
        with tempfile.TemporaryDirectory() as tmp:
            with patch("warmup.llm_brain._bonsai_state_dir", return_value=Path(tmp)), \
                 patch("warmup.llm_brain._probe_hllm_health", return_value=None), \
                 patch("warmup.llm_brain.resolve_hllm_exe", return_value=None), \
                 patch("warmup.llm_brain._probe_bonsai_health", side_effect=statuses), \
                 patch("warmup.llm_brain._find_running_bonsai_pids", return_value=[4242]), \
                 patch("warmup.llm_brain._pid_alive", return_value=True), \
                 patch("warmup.llm_brain.subprocess.Popen") as mock_popen, \
                 patch("warmup.llm_brain.time.sleep", return_value=None):
                api_base = ensure_bonsai_server("http://127.0.0.1:11492/v1", timeout=5.0)
                self.assertEqual(api_base, "http://127.0.0.1:11492/v1")
                mock_popen.assert_not_called()
                self.assertEqual((Path(tmp) / "bonsai_warmup_server.pid").read_text(encoding="utf-8").strip(), "4242")

    def test_bonsai_timeout_terminates_spawned_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "llama-server.exe"
            fake_gguf = Path(tmp) / "Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf"
            fake_proc = MagicMock(pid=99991)
            fake_proc.poll.return_value = None
            with patch("warmup.llm_brain._bonsai_state_dir", return_value=Path(tmp)), \
                 patch("warmup.llm_brain._probe_hllm_health", return_value=None), \
                 patch("warmup.llm_brain.resolve_hllm_exe", return_value=None), \
                 patch("warmup.llm_brain._probe_bonsai_health", return_value=None), \
                 patch("warmup.llm_brain._find_running_bonsai_pids", return_value=[]), \
                 patch("warmup.llm_brain.resolve_bonsai_runtime", return_value=(fake_bin, fake_gguf)), \
                 patch("warmup.llm_brain.httpx.Client") as mock_client_cls, \
                 patch("warmup.llm_brain.subprocess.Popen", return_value=fake_proc) as mock_popen, \
                 patch("warmup.llm_brain._terminate_pid", return_value=True) as mock_kill:
                inst = mock_client_cls.return_value.__enter__.return_value
                inst.get.side_effect = ConnectionError("still loading")
                with self.assertRaises(TimeoutError):
                    ensure_bonsai_server("http://127.0.0.1:11493/v1", timeout=0.25)
                mock_popen.assert_called_once()
                mock_kill.assert_called_once_with(99991)
                self.assertFalse((Path(tmp) / "bonsai_warmup_server.pid").exists())

    def test_bonsai_concurrent_calls_spawn_only_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "llama-server.exe"
            fake_gguf = Path(tmp) / "Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf"
            state = {"ready": False, "spawns": 0}
            state_lock = threading.Lock()

            def fake_health(_url: str, timeout: float = 2.0):
                return 200 if state["ready"] else None

            class _FakeClient:
                def __init__(self, *args, **kwargs):
                    pass

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def get(self, _url: str):
                    if state["ready"]:
                        return MagicMock(status_code=200)
                    raise ConnectionError("starting")

            def fake_popen(*args, **kwargs):
                with state_lock:
                    state["spawns"] += 1
                proc = MagicMock(pid=77771)
                proc.poll.return_value = None
                timer = threading.Timer(0.15, lambda: state.__setitem__("ready", True))
                timer.daemon = True
                timer.start()
                return proc

            results: list[str] = []
            errors: list[BaseException] = []
            barrier = threading.Barrier(2)

            def worker() -> None:
                try:
                    barrier.wait(timeout=2.0)
                    results.append(ensure_bonsai_server("http://127.0.0.1:11498/v1", timeout=5.0))
                except BaseException as exc:
                    errors.append(exc)

            with patch("warmup.llm_brain._bonsai_state_dir", return_value=Path(tmp)), \
                 patch("warmup.llm_brain._probe_hllm_health", return_value=None), \
                 patch("warmup.llm_brain.resolve_hllm_exe", return_value=None), \
                 patch("warmup.llm_brain._probe_bonsai_health", side_effect=fake_health), \
                 patch("warmup.llm_brain._find_running_bonsai_pids", return_value=[]), \
                 patch("warmup.llm_brain.resolve_bonsai_runtime", return_value=(fake_bin, fake_gguf)), \
                 patch("warmup.llm_brain.httpx.Client", _FakeClient), \
                 patch("warmup.llm_brain.subprocess.Popen", side_effect=fake_popen):
                t1 = threading.Thread(target=worker)
                t2 = threading.Thread(target=worker)
                t1.start()
                t2.start()
                t1.join(timeout=6.0)
                t2.join(timeout=6.0)

            self.assertEqual(errors, [])
            self.assertEqual(results, ["http://127.0.0.1:11498/v1", "http://127.0.0.1:11498/v1"])
            self.assertEqual(state["spawns"], 1)

    def test_hllm_gateway_reused_without_spawning_llama(self) -> None:
        health_payload = {"status": "ok", "service": "HLLM", "llm_state": "idle"}
        with patch("warmup.llm_brain._probe_hllm_health", return_value=health_payload), \
             patch("warmup.llm_brain.subprocess.Popen") as mock_popen:
            api_base = ensure_bonsai_server("http://127.0.0.1:11435/v1", timeout=5.0)
            self.assertEqual(api_base, "http://127.0.0.1:11435/v1")
            mock_popen.assert_not_called()

    def test_hllm_vram_leased_skips_chat_gracefully(self) -> None:
        cfg = LlmBrainConfig(enabled=True, provider="bonsai_local", base_url="http://127.0.0.1:11435/v1", model="bonsai-27b")
        leased_health = {"status": "ok", "service": "HLLM", "llm_state": "leased", "vram_leased": True, "lease_caller": "hvideo", "lease_remaining_sec": 120}
        with patch("warmup.llm_brain._probe_hllm_health", return_value=leased_health), \
             patch("warmup.llm_brain.httpx.Client") as mock_client_cls:
            inst = mock_client_cls.return_value.__enter__.return_value
            out = _call_chat_json(cfg, "hello")
            self.assertEqual(out, "")
            inst.post.assert_not_called()

    def test_hllm_stop_calls_admin_unload_and_respects_in_flight(self) -> None:
        busy_health = {"status": "ok", "service": "HLLM", "llm_state": "running", "in_flight_requests": 1, "queued_requests": 0, "llama_pid": 4321}
        idle_running_health = {"status": "ok", "service": "HLLM", "llm_state": "running", "in_flight_requests": 0, "queued_requests": 0, "llama_pid": 4321}

        with patch("warmup.llm_brain._probe_hllm_health", return_value=busy_health), \
             patch("warmup.llm_brain.httpx.Client") as mock_client_cls:
            inst = mock_client_cls.return_value.__enter__.return_value
            res = stop_bonsai_server(11435)
            self.assertFalse(res["stopped"])
            inst.post.assert_not_called()

        fake_unload_resp = MagicMock()
        with patch("warmup.llm_brain._probe_hllm_health", return_value=idle_running_health), \
             patch("warmup.llm_brain.httpx.Client") as mock_client_cls:
            inst = mock_client_cls.return_value.__enter__.return_value
            inst.post.return_value = fake_unload_resp
            res = stop_bonsai_server(11435)
            self.assertTrue(res["stopped"])
            self.assertEqual(res["pid"], 4321)
            inst.post.assert_called_once_with("http://127.0.0.1:11435/admin/unload")

    def test_niche_language_detection_en_vs_vi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "scout.json"
            sp.write_text(
                json.dumps(
                    {
                        "campaigns": [
                            {"name": "GTA 6", "target_lang": "en", "keywords": ["gta 6", "gta 6 leaks"]},
                            {"name": "VN #4 - Phim AI Tiếng Việt", "target_lang": "vi", "keywords": ["phim ai"]},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            lang_en, kws_en = _resolve_niche_language_and_keywords(str(sp), "GTA 6", "1 - GTA 6", "GTA 6")
            self.assertEqual(lang_en, "en")
            self.assertIn("gta 6", kws_en)

            lang_vi, _ = _resolve_niche_language_and_keywords(str(sp), "", "4 - Phim AI vi", "4 - Phim AI vi")
            self.assertEqual(lang_vi, "vi")

    def test_skill_registry_builtin_and_custom_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            custom_dir = Path(tmp)
            plugin_dir = custom_dir / "custom_threads"
            plugin_dir.mkdir(parents=True)
            (plugin_dir / "skill.json").write_text(
                json.dumps(
                    {
                        "id": "custom_threads_pro",
                        "name": "Custom Threads Pro",
                        "version": "2.0.0",
                        "platform": "threads",
                        "description": "Custom override",
                        "capabilities": ["feed_browse", "like"],
                    }
                ),
                encoding="utf-8",
            )
            (plugin_dir / "skill.py").write_text(
                "from warmup.skills.base import BaseWarmupSkill\n"
                "class Skill(BaseWarmupSkill):\n"
                "    async def open_feed(self, ctrl, behavior, mode, seed_query=None): pass\n"
                "    async def extract_visible_items(self, ctrl): return []\n"
                "    async def like_item(self, ctrl, item, handle): return False\n"
                "    async def advance_feed(self, ctrl, behavior, mode): pass\n",
                encoding="utf-8",
            )

            reg = SkillRegistry(custom_dir=custom_dir)
            manifests = reg.list_manifests()
            platforms = {m.platform for m in manifests}
            self.assertTrue({"facebook", "instagram", "tiktok", "threads"}.issubset(platforms))
            th = reg.get_skill_for_platform("threads")
            self.assertIsNotNone(th)
            assert th is not None
            self.assertEqual(th.manifest.id, "custom_threads_pro")
            self.assertEqual(th.manifest.source, "custom")

            # Disabled skill returns None
            self.assertIsNone(reg.get_skill_for_platform("tiktok", disabled_skill_ids={"tiktok_feed"}))

    def test_skills_never_unlike_already_liked_posts(self) -> None:
        reg = SkillRegistry()
        reg.discover()
        ctrl = MagicMock()
        ctrl.human_click = AsyncMock()
        ctrl.pause = AsyncMock()

        async def _check() -> None:
            for plat in ("facebook", "instagram", "tiktok", "threads"):
                sk = reg.get_skill_for_platform(plat)
                assert sk is not None
                # Case 1: item flagged already_liked
                ctrl.page = MagicMock(url="https://example.com/")
                item_liked = FeedItem(item_id=f"{plat}:1", platform=plat, already_liked=True)
                self.assertFalse(await sk.like_item(ctrl, item_liked, _FakeLocator(active_like=False)))
                # Case 2: DOM button reports active/Unlike/aria-pressed=true
                item_dom_liked = FeedItem(item_id=f"{plat}:2", platform=plat, already_liked=False)
                self.assertFalse(await sk.like_item(ctrl, item_dom_liked, _FakeLocator(active_like=True)))
                # Case 3: Fresh item gets clicked
                item_fresh = FeedItem(item_id=f"{plat}:3", platform=plat, already_liked=False)
                self.assertTrue(await sk.like_item(ctrl, item_fresh, _FakeLocator(active_like=False)))

        asyncio.run(_check())
        self.assertEqual(ctrl.human_click.await_count, 4)

    def test_llm_idea_and_keyword_extraction_plus_filtering(self) -> None:
        plan = WarmupPlan.from_dict(
            {
                "id": "p_gta",
                "name": "GTA 6",
                "profile_id": "prof-1",
                "include_keywords": ["GTA 6", "Vice City"],
                "exclude_keywords": ["casino", "giveaway"],
                "seed_queries": ["gta 6 trailer"],
                "llm": {"enabled": True, "provider": "bonsai_local", "decision_mode": "hybrid"},
            }
        )
        item = FeedItem(
            item_id="tt:99",
            platform="tiktok",
            text="New Leonida swamp boat physics spotted in GTA 6 leaks!",
            hashtags=["#gta6", "#leonida"],
            is_video=True,
            video_duration_sec=28.0,
        )
        mock_reply = json.dumps(
            {
                "relevant": True,
                "score": 92,
                "watch_ratio": 0.9,
                "should_like": True,
                "expand_caption": False,
                "reason": "Direct GTA 6 breakdown",
                "new_keywords": ["#Leonida map", "gta 6 trailer", "cá cược", "casino", "GTA 6 boat physics"],
                "idea_worthy": True,
                "idea_hook": "Did you miss this Leonida physics detail in GTA 6?",
                "idea_angle": "Zoom in on water wakes and compare GTA 5 vs GTA 6 trailers",
            }
        )
        with patch("warmup.llm_brain._call_chat_json", return_value=mock_reply):
            dec = decide_post_action(item, plan, 75, target_lang="en")
            self.assertIsNotNone(dec)
            assert dec is not None
            self.assertTrue(dec.idea_worthy)
            self.assertIn("Leonida physics detail", dec.idea_hook)
            self.assertIn("GTA 6", dec.idea_angle)

            filtered = _filter_learned_keywords(dec.new_keywords, plan, "en", [])
            self.assertEqual(filtered, ["Leonida map", "GTA 6 boat physics"])

    def test_push_warmup_idea_to_hvideo(self) -> None:
        idea = {
            "id": "idea-123",
            "plan_id": "wu-profile-01-gta6",
            "profile_id": "prof-1",
            "platform": "tiktok",
            "author": "@gtaleaks",
            "source_url": "https://www.tiktok.com/@gtaleaks/video/7400000000000000001",
            "original_text": "Hidden Vice City Easter egg",
            "score": 90,
            "hook": "Hidden Vice City secret Rockstar hid in trailer 2",
            "angle": "Compare frame-by-frame with classic Vice City",
            "new_keywords": ["Vice City secrets", "Rockstar Easter egg"],
            "video_duration_sec": 35.0,
        }
        plan = {
            "id": "wu-profile-01-gta6",
            "name": "1 - GTA 6 (US EN)",
            "profile_id": "prof-1",
            "niche_preset_id": "preset-1795364186351",
            "include_keywords": ["GTA 6"],
        }
        with patch("warmup.runner.push_candidate_to_hvideo", return_value={"id": 88}) as mock_push:
            res = push_warmup_idea_to_hvideo(idea, plan, target_lang="en")
            self.assertTrue(res["ok"])
            self.assertEqual(res["project_id"], 88)
            cand_arg, camp_arg = mock_push.call_args[0]
            self.assertEqual(cand_arg.url, idea["source_url"])
            self.assertEqual(camp_arg.target_lang, "en")
            self.assertIn("#ViceCitysecrets", cand_arg.ai_hashtags)


if __name__ == "__main__":
    unittest.main()
