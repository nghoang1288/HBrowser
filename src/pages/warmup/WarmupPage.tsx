import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { openUrl } from "@tauri-apps/plugin-opener";
import {
  Badge,
  Button,
  Card,
  Checkbox,
  Input,
  SegmentControl,
  Select,
  Textarea,
  cn,
  type BadgeColor,
} from "@proxyshard/shardx-ui-kit";
import { PageBody, PageHeader } from "../../widgets/PageHeader";
import { useProfile } from "../../entities/profile";
import { useProxy } from "../../entities/proxy";
import { toast } from "../../shared/model/toast";
import { getPublisherConfig, type NichePreset } from "../publisher/api";
import {
  AddIcon,
  AlertIcon,
  DeleteIcon,
  ExternalLinkIcon,
  EyeIcon,
  EyeOffIcon,
  FolderIcon,
  NavPatchLogIcon,
  PlayIcon,
  RefreshIcon,
  SaveIcon,
  StopIcon,
} from "../../shared/icons";
import {
  ALL_WARMUP_PLATFORMS,
  applyWarmupSuggestedKeyword,
  autofillWarmupNiche,
  cancelWarmupRun,
  deleteWarmupIdea,
  deleteWarmupPlan,
  getWarmupConcurrency,
  getWarmupState,
  listWarmupSkills,
  onWarmupEvent,
  openWarmupSkillsDir,
  pushWarmupIdeaToHvideo,
  runWarmupPlan,
  saveWarmupPlan,
  saveWarmupSettings,
  setWarmupBrowserVisibility,
  stopWarmupLocalLlm,
  testWarmupLlm,
  updateWarmupIdeaStatus,
  type WarmupBrowseMode,
  type WarmupConcurrencySnapshot,
  type WarmupDecisionMode,
  type WarmupEventPayload,
  type WarmupIdeaStatus,
  type WarmupLlmProvider,
  type WarmupLlmTestResult,
  type WarmupPlan,
  type WarmupSettings,
  type WarmupSkillManifest,
  type WarmupState,
} from "./api";

type WarmupLogItem = {
  id: number;
  ts: string;
  planId: string;
  platform: string;
  action: string;
  message: string;
};

type RunningPlanProgress = {
  startedAtMs: number;
  platform: string;
  viewed: number;
  watchedVideos: number;
  matched: number;
  liked: number;
  message: string;
};

function createEmptyPlan(defaultProfileId = ""): WarmupPlan {
  return {
    id: "",
    name: "Plan nuôi Profile mới",
    profile_id: defaultProfileId,
    niche_preset_id: "",
    enabled: true,
    platforms: ["facebook", "instagram", "tiktok", "threads"],
    browse_mode: "mixed",
    include_keywords: [],
    exclude_keywords: ["quảng cáo", "bán hàng", "shopee"],
    seed_queries: [],
    niche_description: "",
    min_duration_min: 4,
    max_duration_min: 7,
    min_watch_sec: 12,
    max_watch_sec: 45,
    max_likes_per_platform: 5,
    daily_like_cap_per_platform: 20,
    like_probability: 0.65,
    min_relevance_score: 60,
    interval_hours: 8,
    auto_learn_keywords: true,
    max_new_keywords_per_run: 2,
    suggested_keywords: [],
    last_run_ms: 0,
    last_status: "",
    last_message: "",
    stats_date: "",
    daily_stats: {},
  };
}

function parseListInput(raw: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const part of raw.split(/[\n,]+/)) {
    const s = part.trim();
    const low = s.toLowerCase();
    if (s && !seen.has(low)) {
      seen.add(low);
      out.push(s);
    }
  }
  return out;
}

function formatRelTime(ms: number): string {
  if (!ms) return "Chưa chạy";
  const mins = Math.max(0, Math.round((Date.now() - ms) / 60_000));
  if (mins < 1) return "Vừa xong";
  if (mins < 60) return `${mins} phút trước`;
  const hrs = Math.round(mins / 60);
  if (hrs < 24) return `${hrs} giờ trước`;
  return new Date(ms).toLocaleDateString();
}

function statusBadgeColor(status?: string): BadgeColor {
  switch (status) {
    case "ok":
      return "success";
    case "partial":
    case "blocked":
      return "warning";
    case "failed":
      return "error";
    case "running":
      return "primary";
    default:
      return "gray";
  }
}

export function WarmupPage() {
  const profiles = useProfile((s) => s.profiles);
  const runningBrowsers = useProfile((s) => s.running);
  const proxies = useProxy((s) => s.proxies);
  const initProxies = useProxy((s) => s.init);

  const [activeTab, setActiveTab] = useState<"plans" | "ideas" | "brain" | "history">("plans");
  const [ideaPlanFilter, setIdeaPlanFilter] = useState<string>("");
  const [ideaStatusFilter, setIdeaStatusFilter] = useState<"new" | "queued_hvideo" | "dismissed" | "all">("new");
  const [pushingIdeaId, setPushingIdeaId] = useState<string>("");
  const [state, setState] = useState<WarmupState>({
    settings: {
      max_concurrent_per_ip: 4,
      max_concurrent_total: 16,
      background_minimized: true,
      auto_close_browser: true,
      auto_stop_bonsai_on_idle: true,
      auto_sync_channels_after_warmup: true,
      auto_schedule_enabled: false,
      quiet_hours_start: 1,
      quiet_hours_end: 6,
      disabled_skills: [],
      llm: {
        enabled: true,
        provider: "bonsai_local",
        base_url: "http://127.0.0.1:11435/v1",
        model: "default",
        api_key: "",
        timeout_sec: 15,
        decision_mode: "hybrid",
      },
    },
    plans: [],
    recent_runs: [],
    ideas: [],
  });

  const [concurrency, setConcurrency] = useState<WarmupConcurrencySnapshot>({
    active_total: 0,
    max_total: 16,
    max_per_ip: 4,
    active_plan_ids: [],
    buckets: [],
  });
  const [nichePresets, setNichePresets] = useState<NichePreset[]>([]);
  const [skills, setSkills] = useState<WarmupSkillManifest[]>([]);
  const [skillsDir, setSkillsDir] = useState("");
  const [selectedPlanId, setSelectedPlanId] = useState<string>("");
  const [draft, setDraft] = useState<WarmupPlan>(() => createEmptyPlan());
  const [includeText, setIncludeText] = useState("");
  const [excludeText, setExcludeText] = useState("");
  const [seedText, setSeedText] = useState("");

  const [runningMap, setRunningMap] = useState<Record<string, RunningPlanProgress>>({});
  const [logs, setLogs] = useState<WarmupLogItem[]>([]);
  const [captchaAlert, setCaptchaAlert] = useState<{ planId: string; platform: string; message: string } | null>(null);
  const [autofilling, setAutofilling] = useState(false);
  const [testingLlm, setTestingLlm] = useState(false);
  const [llmTestResult, setLlmTestResult] = useState<WarmupLlmTestResult | null>(null);
  const [batchQueuedIds, setBatchQueuedIds] = useState<string[]>([]);

  const stateRef = useRef(state);
  stateRef.current = state;
  const runningMapRef = useRef(runningMap);
  runningMapRef.current = runningMap;
  const queueRef = useRef<{ ids: string[]; dryRun: boolean }>({ ids: [], dryRun: false });
  const idleStopTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const scheduleAutoStopBonsai = useCallback(() => {
    if (idleStopTimerRef.current) {
      clearTimeout(idleStopTimerRef.current);
    }
    idleStopTimerRef.current = setTimeout(() => {
      idleStopTimerRef.current = null;
      const st = stateRef.current.settings;
      if (
        Object.keys(runningMapRef.current).length > 0 ||
        queueRef.current.ids.length > 0 ||
        !st.auto_stop_bonsai_on_idle ||
        !st.llm.enabled ||
        st.llm.provider !== "bonsai_local"
      ) {
        return;
      }
      void getWarmupConcurrency()
        .then((conc) => {
          if (conc.active_total > 0) return;
          return stopWarmupLocalLlm().then((res) => {
            if (res.stopped) {
              toast.info(res.message);
              const now = new Date();
              const ts = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}:${String(now.getSeconds()).padStart(2, "0")}`;
              setLogs((prev) => [
                ...prev.slice(-180),
                {
                  id: Date.now(),
                  ts,
                  planId: "",
                  platform: "llm",
                  action: "stop_llm",
                  message: res.message,
                },
              ]);
            }
          });
        })
        .catch(() => {});
    }, 1500);
  }, []);

  useEffect(() => {
    return () => {
      if (idleStopTimerRef.current) {
        clearTimeout(idleStopTimerRef.current);
      }
    };
  }, []);

  const proxyById = useMemo(() => {
    const m = new Map<string, (typeof proxies)[number]>();
    for (const p of proxies) m.set(p.id, p);
    return m;
  }, [proxies]);

  const profileById = useMemo(() => {
    const m = new Map<string, (typeof profiles)[number]>();
    for (const p of profiles) m.set(p.id, p);
    return m;
  }, [profiles]);

  const bucketForProfile = useCallback(
    (profileId: string): { key: string; label: string; hasProxy: boolean } => {
      const prof = profileById.get(profileId);
      const px = prof?.proxy_id ? proxyById.get(prof.proxy_id) : undefined;
      if (px) {
        return {
          key: `proxy:${px.host.trim().toLowerCase()}:${px.port}:${px.username.trim()}`,
          label: px.name ? `Proxy ${px.name} (${px.host}:${px.port})` : `Proxy ${px.host}:${px.port}`,
          hasProxy: true,
        };
      }
      return { key: "direct:host", label: "IP máy chủ (Direct)", hasProxy: false };
    },
    [profileById, proxyById],
  );

  const loadPlanIntoDraft = useCallback((plan: WarmupPlan) => {
    setSelectedPlanId(plan.id);
    setDraft({
      ...plan,
      auto_learn_keywords: plan.auto_learn_keywords ?? true,
      max_new_keywords_per_run: plan.max_new_keywords_per_run ?? 2,
      suggested_keywords: plan.suggested_keywords ?? [],
    });
    setIncludeText(plan.include_keywords.join(", "));
    setExcludeText(plan.exclude_keywords.join(", "));
    setSeedText(plan.seed_queries.join("\n"));
  }, []);

  const refreshAll = useCallback(async () => {
    try {
      const [st, conc, pubCfg, sk] = await Promise.all([
        getWarmupState(),
        getWarmupConcurrency(),
        getPublisherConfig().catch(() => null),
        listWarmupSkills().catch(() => []),
      ]);
      setState(st);
      setConcurrency(conc);
      if (pubCfg?.niche_presets) setNichePresets(pubCfg.niche_presets);
      setSkills(sk);
      if (st.plans.length > 0 && !st.plans.some((p) => p.id === selectedPlanId)) {
        loadPlanIntoDraft(st.plans[0]);
      }
    } catch (e) {
      toast.fail({ title: "Không tải được dữ liệu Nuôi Profile", detail: e });
    }
  }, [loadPlanIntoDraft, selectedPlanId]);

  useEffect(() => {
    void initProxies();
    void refreshAll();
    void openWarmupSkillsDir().then(setSkillsDir).catch(() => {});
  }, [initProxies, refreshAll]);

  useEffect(() => {
    let seq = 1;
    let unlisten: (() => void) | undefined;
    void onWarmupEvent((ev: WarmupEventPayload) => {
      const now = new Date();
      const ts = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}:${String(now.getSeconds()).padStart(2, "0")}`;
      if (ev.message) {
        setLogs((prev) => [
          ...prev.slice(-180),
          {
            id: seq++,
            ts,
            planId: ev.plan_id,
            platform: ev.platform || "warmup",
            action: ev.action || ev.kind,
            message: ev.message,
          },
        ]);
      }
      if (ev.kind === "warmup_progress" || ev.kind === "warmup_log" || ev.kind === "warmup_action") {
        setRunningMap((prev) => {
          const cur = prev[ev.plan_id];
          if (!cur) return prev;
          return {
            ...prev,
            [ev.plan_id]: {
              ...cur,
              platform: ev.platform || cur.platform,
              viewed: ev.viewed ?? cur.viewed,
              watchedVideos: ev.watched_videos ?? cur.watchedVideos,
              matched: ev.matched ?? cur.matched,
              liked: ev.liked ?? cur.liked,
              message: ev.message || cur.message,
            },
          };
        });
      }
      if (ev.kind === "warmup_captcha" || ev.kind === "warmup_blocked") {
        setCaptchaAlert({
          planId: ev.plan_id,
          platform: ev.platform,
          message: ev.message,
        });
      }
    }).then((fn) => {
      unlisten = fn;
    });
    return () => {
      unlisten?.();
    };
  }, []);

  const refreshConcurrency = useCallback(async () => {
    try {
      const c = await getWarmupConcurrency();
      setConcurrency(c);
    } catch {
      // ignore transient poll error
    }
  }, []);

  const dispatchQueuedPlans = useCallback(async () => {
    if (queueRef.current.ids.length === 0) return;
    const settings = stateRef.current.settings;
    const maxPerIp = Math.max(1, settings.max_concurrent_per_ip || 4);
    const maxTotal = Math.max(1, settings.max_concurrent_total || 16);

    const activeIds = Object.keys(runningMapRef.current);
    const bucketCounts: Record<string, number> = {};
    const activeProfiles = new Set<string>();
    for (const pid of activeIds) {
      const p = stateRef.current.plans.find((x) => x.id === pid);
      if (p) {
        activeProfiles.add(p.profile_id);
        const b = bucketForProfile(p.profile_id).key;
        bucketCounts[b] = (bucketCounts[b] ?? 0) + 1;
      }
    }

    let totalRunning = activeIds.length;
    const remaining: string[] = [];
    const toStart: string[] = [];

    for (const id of queueRef.current.ids) {
      const plan = stateRef.current.plans.find((x) => x.id === id);
      if (!plan || !plan.profile_id) continue;
      if (runningMapRef.current[id] || activeProfiles.has(plan.profile_id)) {
        continue;
      }
      const bKey = bucketForProfile(plan.profile_id).key;
      const curBucket = bucketCounts[bKey] ?? 0;
      if (totalRunning < maxTotal && curBucket < maxPerIp) {
        totalRunning += 1;
        bucketCounts[bKey] = curBucket + 1;
        activeProfiles.add(plan.profile_id);
        toStart.push(id);
      } else {
        remaining.push(id);
      }
    }

    queueRef.current.ids = remaining;
    setBatchQueuedIds(remaining);

    for (const id of toStart) {
      void startSinglePlan(id, queueRef.current.dryRun, undefined);
    }
  }, [bucketForProfile]);

  const startSinglePlan = useCallback(
    async (planId: string, dryRun = false, showWindow?: boolean) => {
      const plan = stateRef.current.plans.find((p) => p.id === planId);
      if (!plan) return;
      if (!plan.profile_id) {
        toast.err(`Plan "${plan.name}" chưa chọn Browser Profile.`);
        return;
      }
      if (idleStopTimerRef.current) {
        clearTimeout(idleStopTimerRef.current);
        idleStopTimerRef.current = null;
      }
      setRunningMap((prev) => ({
        ...prev,
        [planId]: {
          startedAtMs: Date.now(),
          platform: plan.platforms[0] ?? "warmup",
          viewed: 0,
          watchedVideos: 0,
          matched: 0,
          liked: 0,
          message: "Đang khởi tạo CDP...",
        },
      }));
      void refreshConcurrency();
      try {
        const nextState = await runWarmupPlan(planId, dryRun, showWindow);
        setState(nextState);
        toast.ok(`Hoàn tất nuôi Profile "${plan.name}".`);
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        if (!msg.toLowerCase().includes("đã dừng")) {
          toast.fail({ title: `Lỗi nuôi "${plan.name}"`, detail: msg });
        }
      } finally {
        setRunningMap((prev) => {
          const copy = { ...prev };
          delete copy[planId];
          return copy;
        });
        void refreshConcurrency();
        setTimeout(() => {
          void dispatchQueuedPlans();
        }, 300);
        scheduleAutoStopBonsai();
      }
    },
    [dispatchQueuedPlans, refreshConcurrency, scheduleAutoStopBonsai],
  );

  const handleRunAllEnabled = (dryRun = false) => {
    const enabled = state.plans.filter((p) => p.enabled && p.profile_id);
    if (enabled.length === 0) {
      toast.warn({ title: "Chưa có Plan nào được bật và gắn Profile." });
      return;
    }
    queueRef.current = { ids: enabled.map((p) => p.id), dryRun };
    setBatchQueuedIds(enabled.map((p) => p.id));
    void dispatchQueuedPlans();
  };

  const handleCancel = async (planId?: string) => {
    if (!planId) {
      queueRef.current.ids = [];
      setBatchQueuedIds([]);
    } else {
      queueRef.current.ids = queueRef.current.ids.filter((id) => id !== planId);
      setBatchQueuedIds([...queueRef.current.ids]);
    }
    try {
      await cancelWarmupRun(planId ?? null);
      toast.info(planId ? "Đã gửi lệnh dừng Plan." : "Đã gửi lệnh dừng tất cả phiên nuôi.");
      if (!planId) scheduleAutoStopBonsai();
    } catch (e) {
      toast.fail({ title: "Dừng thất bại", detail: e });
    }
  };

  // 60s background Auto-Warmup scheduler (respects quiet hours, interval jitter, and per-IP caps)
  useEffect(() => {
    if (!state.settings.auto_schedule_enabled) return;
    const tick = () => {
      const hr = new Date().getHours();
      const qs = state.settings.quiet_hours_start;
      const qe = state.settings.quiet_hours_end;
      const inQuiet = qs <= qe ? hr >= qs && hr < qe : hr >= qs || hr < qe;
      if (inQuiet) return;

      const now = Date.now();
      const due = stateRef.current.plans.filter((p) => {
        if (!p.enabled || !p.profile_id || runningMapRef.current[p.id]) return false;
        if (p.last_run_ms === 0) return true;
        const intervalMs = Math.max(1, p.interval_hours) * 3_600_000;
        return now - p.last_run_ms >= intervalMs;
      });
      if (due.length > 0) {
        const merged = Array.from(new Set([...queueRef.current.ids, ...due.map((d) => d.id)]));
        queueRef.current = { ids: merged, dryRun: false };
        setBatchQueuedIds(merged);
        void dispatchQueuedPlans();
      }
    };
    const timer = setInterval(tick, 60_000);
    return () => clearInterval(timer);
  }, [state.settings.auto_schedule_enabled, state.settings.quiet_hours_start, state.settings.quiet_hours_end, dispatchQueuedPlans]);

  const handleSavePlan = async () => {
    if (!draft.name.trim()) {
      toast.err("Hãy nhập tên Plan.");
      return;
    }
    if (!draft.profile_id) {
      toast.err("Hãy chọn Browser Profile cho Plan.");
      return;
    }
    if (draft.platforms.length === 0) {
      toast.err("Hãy chọn ít nhất 1 nền tảng.");
      return;
    }
    const payload: WarmupPlan = {
      ...draft,
      name: draft.name.trim(),
      include_keywords: parseListInput(includeText),
      exclude_keywords: parseListInput(excludeText),
      seed_queries: parseListInput(seedText),
    };
    try {
      const next = await saveWarmupPlan(payload);
      setState(next);
      const saved =
        next.plans.find((p) => p.id === payload.id) ??
        next.plans[next.plans.length - 1];
      if (saved) loadPlanIntoDraft(saved);
      toast.saved(`Đã lưu Plan "${payload.name}".`);
    } catch (e) {
      toast.fail({ title: "Lưu Plan thất bại", detail: e });
    }
  };

  const handleDeletePlan = async (planId: string) => {
    try {
      const next = await deleteWarmupPlan(planId);
      setState(next);
      if (selectedPlanId === planId) {
        if (next.plans.length > 0) loadPlanIntoDraft(next.plans[0]);
        else loadPlanIntoDraft(createEmptyPlan(profiles[0]?.id ?? ""));
      }
      toast.ok("Đã xóa Plan.");
    } catch (e) {
      toast.fail({ title: "Xóa Plan thất bại", detail: e });
    }
  };

  const handleAutofill = async () => {
    if (!draft.profile_id) {
      toast.err("Chọn Profile trước khi AI tự điền từ khóa.");
      return;
    }
    setAutofilling(true);
    try {
      const res = await autofillWarmupNiche(draft.profile_id, draft.niche_preset_id, draft.name);
      setIncludeText((res.include_keywords || []).join(", "));
      setExcludeText((res.exclude_keywords || []).join(", "));
      setSeedText((res.seed_queries || []).join("\n"));
      setDraft((d) => ({
        ...d,
        niche_description: res.niche_description || d.niche_description,
      }));
      toast.ok(`AI đã gợi ý ${res.include_keywords?.length ?? 0} từ khóa (${res.source}).`);
    } catch (e) {
      toast.fail({ title: "AI tự điền thất bại", detail: e });
    } finally {
      setAutofilling(false);
    }
  };

  const persistSettings = async (nextSettings: WarmupSettings) => {
    try {
      const saved = await saveWarmupSettings(nextSettings);
      setState((prev) => ({ ...prev, settings: saved }));
      const sk = await listWarmupSkills().catch(() => skills);
      setSkills(sk);
      toast.saved("Đã lưu cấu hình Warm-up & Local LLM.");
    } catch (e) {
      toast.fail({ title: "Lưu cấu hình thất bại", detail: e });
    }
  };

  const handleTestLlm = async () => {
    setTestingLlm(true);
    try {
      const res = await testWarmupLlm(state.settings.llm);
      setLlmTestResult(res);
      if (res.ok && !state.settings.llm.model && res.model) {
        setState((prev) => ({
          ...prev,
          settings: {
            ...prev.settings,
            llm: { ...prev.settings.llm, model: res.model },
          },
        }));
      }
      if (res.ok) toast.ok(res.message);
      else toast.warn({ title: "Local LLM chưa sẵn sàng", detail: res.message });
    } catch (e) {
      toast.fail({ title: "Kiểm tra Local LLM thất bại", detail: e });
    } finally {
      setTestingLlm(false);
    }
  };

  const profileOptions = useMemo(
    () => [
      { label: "-- Chọn Browser Profile --", value: "" },
      ...profiles.map((p) => {
        const b = bucketForProfile(p.id);
        const tag = runningBrowsers[p.id] ? " [Đang mở]" : "";
        return {
          label: `${p.name} (${b.hasProxy ? b.label : "Direct IP"})${tag}`,
          value: p.id,
        };
      }),
    ],
    [profiles, runningBrowsers, bucketForProfile],
  );

  const nicheOptions = useMemo(
    () => [
      { label: "-- Không gắn Preset Niche --", value: "" },
      ...nichePresets.map((n) => ({ label: n.name, value: n.id })),
    ],
    [nichePresets],
  );

  const handleApplySuggestedKeyword = async (
    planId: string,
    keyword: string,
    target: "seed" | "include" | "dismiss",
  ) => {
    try {
      const next = await applyWarmupSuggestedKeyword(planId, keyword, target);
      setState(next);
      if (selectedPlanId === planId) {
        const updatedPlan = next.plans.find((p) => p.id === planId);
        if (updatedPlan) loadPlanIntoDraft(updatedPlan);
      }
      if (target === "seed") toast.ok(`Đã thêm "${keyword}" vào Từ khóa tìm kiếm mồi.`);
      else if (target === "include") toast.ok(`Đã thêm "${keyword}" vào Từ khóa khớp niche.`);
    } catch (e) {
      toast.fail({ title: "Cập nhật từ khóa trend thất bại", detail: e });
    }
  };

  const handleIdeaStatus = async (ideaId: string, status: WarmupIdeaStatus) => {
    try {
      const next = await updateWarmupIdeaStatus(ideaId, status);
      setState(next);
    } catch (e) {
      toast.fail({ title: "Cập nhật trạng thái ý tưởng thất bại", detail: e });
    }
  };

  const handleDeleteIdea = async (ideaId: string) => {
    try {
      const next = await deleteWarmupIdea(ideaId);
      setState(next);
    } catch (e) {
      toast.fail({ title: "Xóa ý tưởng thất bại", detail: e });
    }
  };

  const handleBrowserVisibility = async (profileId: string, visible: boolean) => {
    try {
      await setWarmupBrowserVisibility(profileId, visible);
    } catch (e) {
      toast.fail({
        title: visible ? "Không hiện được cửa sổ trình duyệt" : "Không ẩn được cửa sổ trình duyệt",
        detail: e,
      });
    }
  };

  const handlePushIdeaToHvideo = async (ideaId: string) => {
    setPushingIdeaId(ideaId);
    try {
      const res = await pushWarmupIdeaToHvideo(ideaId);
      if (res.state) setState(res.state);
      toast.ok(res.message || "Đã đẩy ý tưởng sang Hvideo AutoPilot.");
    } catch (e) {
      toast.fail({ title: "Đẩy sang Hvideo thất bại", detail: e });
    } finally {
      setPushingIdeaId("");
    }
  };

  const runningCount = Object.keys(runningMap).length;
  const newIdeasCount = useMemo(
    () => (state.ideas || []).filter((i) => (i.status || "new") === "new").length,
    [state.ideas],
  );
  const totalSuggestedCount = useMemo(
    () => state.plans.reduce((sum, p) => sum + (p.suggested_keywords?.length || 0), 0),
    [state.plans],
  );
  const filteredSuggestedPlans = useMemo(
    () =>
      state.plans.filter(
        (p) =>
          (p.suggested_keywords?.length || 0) > 0 &&
          (!ideaPlanFilter || p.id === ideaPlanFilter),
      ),
    [state.plans, ideaPlanFilter],
  );
  const filteredIdeas = useMemo(
    () =>
      (state.ideas || []).filter((idea) => {
        if (ideaPlanFilter && idea.plan_id !== ideaPlanFilter) return false;
        const st = idea.status || "new";
        if (ideaStatusFilter !== "all" && st !== ideaStatusFilter) return false;
        return true;
      }),
    [state.ideas, ideaPlanFilter, ideaStatusFilter],
  );

  return (
    <>
      <PageHeader
        title="Nuôi Profile & Lướt Feed"
        count={state.plans.length}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Badge color={runningCount > 0 ? "primary" : "gray"} variant="soft" size="small">
              Đang chạy: {runningCount} | Max {state.settings.max_concurrent_per_ip} / IP
            </Badge>
            <Button
              size="xsmall"
              mode="stroke"
              variant={state.settings.auto_schedule_enabled ? "primary" : "neutral"}
              leftIcon={state.settings.auto_schedule_enabled ? <StopIcon className="size-3.5" /> : <PlayIcon className="size-3.5" />}
              onClick={() =>
                void persistSettings({
                  ...state.settings,
                  auto_schedule_enabled: !state.settings.auto_schedule_enabled,
                })
              }
            >
              {state.settings.auto_schedule_enabled ? "Auto lịch: Bật" : "Auto lịch: Tắt"}
            </Button>
            {(runningCount > 0 || batchQueuedIds.length > 0) && (
              <Button
                size="xsmall"
                mode="filled"
                variant="error"
                leftIcon={<StopIcon className="size-3.5" />}
                onClick={() => void handleCancel()}
              >
                Dừng tất cả ({runningCount + batchQueuedIds.length})
              </Button>
            )}
            <Button
              size="xsmall"
              mode="filled"
              variant="primary"
              leftIcon={<PlayIcon className="size-3.5" />}
              onClick={() => handleRunAllEnabled(false)}
            >
              Chạy tất cả (theo IP)
            </Button>
            <SegmentControl
              fit
              size="xsmall"
              value={activeTab}
              onChange={(v) => setActiveTab(v as "plans" | "ideas" | "brain" | "history")}
              items={[
                { label: `Kế hoạch (${state.plans.length})`, value: "plans" },
                { label: `Ý tưởng & Trend (${newIdeasCount + totalSuggestedCount})`, value: "ideas" },
                { label: `Local LLM & Skills (${skills.length})`, value: "brain" },
                { label: `Lịch sử (${state.recent_runs.length})`, value: "history" },
              ]}
            />
          </div>
        }
      />

      <PageBody>
        {captchaAlert && (() => {
          const alertPlan = state.plans.find((x) => x.id === captchaAlert.planId);
          const alertProf = alertPlan ? profileById.get(alertPlan.profile_id) : undefined;
          const alertWho = alertProf?.name ?? alertPlan?.name ?? captchaAlert.planId;
          return (
            <Card variant="surface" padding="sm" className="mb-3 border-warning-base bg-warning-lighter">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-ui text-text-strong-950">
                  <AlertIcon className="size-4 text-warning-base" />
                  <span>
                    <b>[{captchaAlert.platform.toUpperCase()} | {alertWho}]</b> {captchaAlert.message}
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  {alertPlan?.profile_id && (
                    <Button
                      size="xsmall"
                      mode="filled"
                      variant="primary"
                      leftIcon={<EyeIcon className="size-3.5" />}
                      onClick={() => void handleBrowserVisibility(alertPlan.profile_id, true)}
                    >
                      Mở cửa sổ trình duyệt
                    </Button>
                  )}
                  <Button size="xsmall" mode="ghost" variant="neutral" onClick={() => setCaptchaAlert(null)}>
                    Đóng
                  </Button>
                </div>
              </div>
            </Card>
          );
        })()}

        {concurrency.buckets.length > 0 && (
          <Card variant="surface" padding="sm" className="mb-3">
            <div className="flex flex-wrap items-center gap-2 text-secondary text-text-sub-600">
              <span className="font-medium text-text-strong-950">Luồng theo IP đang chạy:</span>
              {concurrency.buckets.map((b) => (
                <Badge key={b.bucket_key} color={b.running >= b.limit ? "warning" : "primary"} variant="soft" size="small">
                  {b.label}: {b.running}/{b.limit}
                </Badge>
              ))}
              {batchQueuedIds.length > 0 && (
                <Badge color="information" variant="soft" size="small">
                  Đang xếp hàng đợi slot IP: {batchQueuedIds.length}
                </Badge>
              )}
            </div>
          </Card>
        )}

        {activeTab === "plans" && (
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
            {/* Left column: Profile Plans */}
            <Card variant="surface" padding="sm" className="flex flex-col gap-2.5 xl:col-span-5">
              <div className="flex items-center justify-between border-b border-stroke-soft-200 px-2 pb-2">
                <span className="text-section-label font-semibold text-text-strong-950">
                  Danh sách Profile Plans ({state.plans.length})
                </span>
                <div className="flex items-center gap-1.5">
                  <Button
                    size="xsmall"
                    mode="stroke"
                    variant="neutral"
                    leftIcon={<RefreshIcon className="size-3.5" />}
                    onClick={() => void refreshAll()}
                  >
                    Làm mới
                  </Button>
                  <Button
                    size="xsmall"
                    mode="filled"
                    variant="primary"
                    leftIcon={<AddIcon className="size-3.5" />}
                    onClick={() => loadPlanIntoDraft(createEmptyPlan(profiles[0]?.id ?? ""))}
                  >
                    Tạo Plan
                  </Button>
                </div>
              </div>

              {state.plans.length === 0 ? (
                <div className="rounded-control border border-dashed border-stroke-soft-200 p-4 text-center text-secondary text-text-sub-600">
                  Chưa có Plan nào. Hãy chọn Browser Profile bên phải, bấm AI tự điền từ khóa và lưu Plan đầu tiên.
                </div>
              ) : (
                <div className="flex flex-col gap-2">
                  {state.plans.map((p) => {
                    const prof = profileById.get(p.profile_id);
                    const bucket = bucketForProfile(p.profile_id);
                    const prog = runningMap[p.id];
                    const isQueued = batchQueuedIds.includes(p.id);
                    const totals = Object.values(p.daily_stats || {}).reduce(
                      (acc, s) => ({
                        viewed: acc.viewed + (s.viewed || 0),
                        videos: acc.videos + (s.watched_videos || 0),
                        matched: acc.matched + (s.matched || 0),
                        liked: acc.liked + (s.liked || 0),
                      }),
                      { viewed: 0, videos: 0, matched: 0, liked: 0 },
                    );
                    const selected = selectedPlanId === p.id;
                    return (
                      <div
                        key={p.id}
                        onClick={() => loadPlanIntoDraft(p)}
                        className={cn(
                          "cursor-pointer rounded-control border p-2.5 transition-colors",
                          selected
                            ? "border-primary-base bg-primary-lighter/30"
                            : "border-stroke-soft-200 bg-bg-white-0 hover:bg-bg-weak-50",
                        )}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="truncate text-ui font-semibold text-text-strong-950">
                                {p.name}
                              </span>
                              {!p.enabled && (
                                <Badge color="gray" variant="soft" size="small">
                                  Tắt
                                </Badge>
                              )}
                              {prog ? (
                                <Badge color="primary" variant="soft" size="small">
                                  Đang lướt {prog.platform}
                                </Badge>
                              ) : isQueued ? (
                                <Badge color="information" variant="soft" size="small">
                                  Đang xếp hàng
                                </Badge>
                              ) : p.last_status ? (
                                <Badge color={statusBadgeColor(p.last_status)} variant="soft" size="small">
                                  {p.last_status}
                                </Badge>
                              ) : null}
                            </div>
                            <div className="mt-0.5 text-secondary text-text-sub-600">
                              Profile: <b>{prof?.name ?? (p.profile_id || "Chưa chọn")}</b> | {bucket.label}
                            </div>
                          </div>

                          <div className="flex shrink-0 items-center gap-1" onClick={(e) => e.stopPropagation()}>
                            {prog ? (
                              <>
                                <Button
                                  size="2xsmall"
                                  mode="stroke"
                                  variant="neutral"
                                  leftIcon={<EyeIcon className="size-3" />}
                                  onClick={() => void handleBrowserVisibility(p.profile_id, true)}
                                >
                                  Hiện
                                </Button>
                                <Button
                                  size="2xsmall"
                                  mode="stroke"
                                  variant="neutral"
                                  leftIcon={<EyeOffIcon className="size-3" />}
                                  onClick={() => void handleBrowserVisibility(p.profile_id, false)}
                                >
                                  Ẩn
                                </Button>
                                <Button
                                  size="2xsmall"
                                  mode="filled"
                                  variant="error"
                                  leftIcon={<StopIcon className="size-3" />}
                                  onClick={() => void handleCancel(p.id)}
                                >
                                  Dừng
                                </Button>
                              </>
                            ) : (
                              <>
                                <Button
                                  size="2xsmall"
                                  mode="filled"
                                  variant="primary"
                                  leftIcon={<PlayIcon className="size-3" />}
                                  onClick={() => void startSinglePlan(p.id, false)}
                                >
                                  Chạy
                                </Button>
                                <Button
                                  size="2xsmall"
                                  mode="stroke"
                                  variant="neutral"
                                  onClick={() => void startSinglePlan(p.id, true, true)}
                                >
                                  Dry-run
                                </Button>
                                <Button
                                  size="2xsmall"
                                  mode="ghost"
                                  variant="error"
                                  leftIcon={<DeleteIcon className="size-3" />}
                                  onClick={() => void handleDeletePlan(p.id)}
                                >
                                  Xóa
                                </Button>
                              </>
                            )}
                          </div>
                        </div>

                        <div className="mt-2 flex flex-wrap items-center gap-1.5">
                          {p.platforms.map((plat) => (
                            <Badge key={plat} color="gray" variant="soft" size="small">
                              {plat.toUpperCase()}
                            </Badge>
                          ))}
                          <span className="ml-auto text-secondary text-text-sub-600">
                            Hôm nay: Xem {totals.viewed} | Video {totals.videos} | Khớp {totals.matched} | Like {totals.liked} | {formatRelTime(p.last_run_ms)}
                          </span>
                        </div>

                        {prog && (
                          <div className="mt-1.5 rounded-control bg-bg-weak-50 px-2 py-1 text-secondary text-text-sub-600">
                            Đã xem {prog.viewed} | Video {prog.watchedVideos} | Khớp {prog.matched} | Like {prog.liked} — {prog.message}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </Card>

            {/* Right column: Plan Editor & Live Console */}
            <div className="flex flex-col gap-4 xl:col-span-7">
              <Card variant="surface" padding="md" className="flex flex-col gap-3">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stroke-soft-200 pb-2">
                  <span className="text-section-label font-semibold text-text-strong-950">
                    {draft.id ? `Chỉnh sửa Plan: ${draft.name}` : "Tạo Plan nuôi Profile mới"}
                  </span>
                  <div className="flex items-center gap-2">
                    <Checkbox
                      label="Bật Plan này"
                      checked={draft.enabled}
                      onCheckedChange={(chk) => setDraft({ ...draft, enabled: chk })}
                    />
                    <Button
                      size="xsmall"
                      mode="stroke"
                      variant="primary"
                      leftIcon={<NavPatchLogIcon className="size-3.5" />}
                      isLoading={autofilling}
                      onClick={() => void handleAutofill()}
                    >
                      AI tự điền từ khóa
                    </Button>
                    <Button
                      size="xsmall"
                      mode="filled"
                      variant="primary"
                      leftIcon={<SaveIcon className="size-3.5" />}
                      onClick={() => void handleSavePlan()}
                    >
                      Lưu Plan
                    </Button>
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                  <Input
                    label="Tên Plan / Chủ đề"
                    inputSize="small"
                    value={draft.name}
                    onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                    placeholder="VD: Nick GTA 6 US"
                  />
                  <div className="flex flex-col gap-1">
                    <span className="text-field-label font-medium text-text-strong-950">Browser Profile</span>
                    <Select
                      size="small"
                      options={profileOptions}
                      value={draft.profile_id}
                      onChange={(val) => {
                        const prof = profileById.get(val || "");
                        setDraft((d) => ({
                          ...d,
                          profile_id: val || "",
                          name: d.id ? d.name : prof ? `Nuôi ${prof.name}` : d.name,
                        }));
                      }}
                    />
                  </div>
                  <div className="flex flex-col gap-1">
                    <span className="text-field-label font-medium text-text-strong-950">Niche Preset (tùy chọn)</span>
                    <Select
                      size="small"
                      options={nicheOptions}
                      value={draft.niche_preset_id}
                      onChange={(val) => setDraft({ ...draft, niche_preset_id: val || "" })}
                    />
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3 rounded-control border border-stroke-soft-200 bg-bg-weak-50 p-2.5">
                  <div className="flex flex-wrap items-center gap-3">
                    <span className="text-field-label font-medium text-text-strong-950">Nền tảng lướt:</span>
                    {ALL_WARMUP_PLATFORMS.map((plat) => {
                      const checked = draft.platforms.includes(plat.id);
                      return (
                        <Checkbox
                          key={plat.id}
                          label={plat.label}
                          checked={checked}
                          onCheckedChange={(chk) =>
                            setDraft((d) => ({
                              ...d,
                              platforms: chk
                                ? Array.from(new Set([...d.platforms, plat.id]))
                                : d.platforms.filter((x) => x !== plat.id),
                            }))
                          }
                        />
                      );
                    })}
                  </div>
                  <SegmentControl
                    fit
                    size="xsmall"
                    value={draft.browse_mode}
                    onChange={(v) => setDraft({ ...draft, browse_mode: v as WarmupBrowseMode })}
                    items={[
                      { label: "Mixed (35% Search + 65% Feed)", value: "mixed" },
                      { label: "Chỉ Feed", value: "feed_only" },
                      { label: "Tìm kiếm mồi", value: "search_seed" },
                    ]}
                  />
                </div>

                <Input
                  label="Mô tả Persona / Chủ đề cho Local LLM"
                  inputSize="small"
                  value={draft.niche_description}
                  onChange={(e) => setDraft({ ...draft, niche_description: e.target.value })}
                  placeholder="VD: Người chơi game thế giới mở, thích tin tức GTA 6, phân tích map và clip gameplay"
                />

                <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                  <Textarea
                    label="Từ khóa khớp niche (phẩy hoặc xuống dòng)"
                    rows={3}
                    value={includeText}
                    onChange={(e) => setIncludeText(e.target.value)}
                    placeholder="gta 6, vice city, rockstar, trailer"
                  />
                  <Textarea
                    label="Từ khóa loại trừ (bỏ qua ngay)"
                    rows={3}
                    value={excludeText}
                    onChange={(e) => setExcludeText(e.target.value)}
                    placeholder="quảng cáo, bán hàng, shopee"
                  />
                  <Textarea
                    label="Từ khóa tìm kiếm mồi (mỗi dòng 1 câu)"
                    rows={3}
                    value={seedText}
                    onChange={(e) => setSeedText(e.target.value)}
                    placeholder={"gta 6 leaks\nvice city secrets"}
                  />
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3 rounded-control border border-stroke-soft-200 bg-bg-weak-50 px-3 py-2">
                  <Checkbox
                    label="Tự động học từ khóa trend mới vào Seed khi lướt (Local LLM)"
                    checked={draft.auto_learn_keywords}
                    onCheckedChange={(chk) => setDraft({ ...draft, auto_learn_keywords: chk })}
                  />
                  <div className="w-44">
                    <Input
                      label="Số từ khóa học tối đa / phiên (0-5)"
                      inputSize="small"
                      type="number"
                      value={String(draft.max_new_keywords_per_run)}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          max_new_keywords_per_run: Math.max(0, Math.min(5, Number(e.target.value) || 0)),
                        })
                      }
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 lg:grid-cols-7">
                  <Input
                    label="Phút tối thiểu / kênh"
                    inputSize="small"
                    type="number"
                    value={String(draft.min_duration_min)}
                    onChange={(e) => setDraft({ ...draft, min_duration_min: Number(e.target.value) || 1 })}
                  />
                  <Input
                    label="Phút tối đa / kênh"
                    inputSize="small"
                    type="number"
                    value={String(draft.max_duration_min)}
                    onChange={(e) => setDraft({ ...draft, max_duration_min: Number(e.target.value) || 5 })}
                  />
                  <Input
                    label="Xem video từ (s)"
                    inputSize="small"
                    type="number"
                    value={String(draft.min_watch_sec)}
                    onChange={(e) => setDraft({ ...draft, min_watch_sec: Number(e.target.value) || 12 })}
                  />
                  <Input
                    label="Xem video đến (s)"
                    inputSize="small"
                    type="number"
                    value={String(draft.max_watch_sec)}
                    onChange={(e) => setDraft({ ...draft, max_watch_sec: Number(e.target.value) || 45 })}
                  />
                  <Input
                    label="Max Like / phiên"
                    inputSize="small"
                    type="number"
                    value={String(draft.max_likes_per_platform)}
                    onChange={(e) => setDraft({ ...draft, max_likes_per_platform: Number(e.target.value) || 0 })}
                  />
                  <Input
                    label="Tỷ lệ Like (0-0.9)"
                    inputSize="small"
                    type="number"
                    step="0.05"
                    value={String(draft.like_probability)}
                    onChange={(e) => setDraft({ ...draft, like_probability: Number(e.target.value) || 0.65 })}
                  />
                  <Input
                    label="Lặp lại (giờ)"
                    inputSize="small"
                    type="number"
                    value={String(draft.interval_hours)}
                    onChange={(e) => setDraft({ ...draft, interval_hours: Number(e.target.value) || 8 })}
                  />
                </div>
              </Card>

              <Card variant="surface" padding="sm" className="flex flex-col gap-2">
                <div className="flex items-center justify-between border-b border-stroke-soft-200 px-2 pb-1.5">
                  <span className="text-section-label font-semibold text-text-strong-950">
                    Nhật ký lướt Feed thời gian thực ({logs.length})
                  </span>
                  <Button size="2xsmall" mode="ghost" variant="neutral" onClick={() => setLogs([])}>
                    Xóa log
                  </Button>
                </div>
                <div className="max-h-64 overflow-y-auto rounded-control bg-bg-weak-50 p-2 font-mono text-xs text-text-sub-600">
                  {logs.length === 0 ? (
                    <div className="py-6 text-center">Chưa có log hoạt động. Bấm Chạy hoặc Dry-run trên 1 Plan để theo dõi.</div>
                  ) : (
                    logs.map((l) => (
                      <div key={l.id} className="border-b border-stroke-soft-200/50 py-1 last:border-0">
                        <span className="text-text-soft-400">[{l.ts}]</span>{" "}
                        <span className="font-semibold text-text-strong-950">[{l.platform}]</span> {l.message}
                      </div>
                    ))
                  )}
                </div>
              </Card>
            </div>
          </div>
        )}

        {activeTab === "ideas" && (
          <div className="flex flex-col gap-4">
            <Card variant="surface" padding="sm">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-2">
                  <div className="w-60">
                    <Select
                      size="small"
                      value={ideaPlanFilter}
                      options={[
                        { label: "Tất cả Plan / Profile", value: "" },
                        ...state.plans.map((p) => ({
                          label: p.name,
                          value: p.id,
                        })),
                      ]}
                      onChange={(val) => setIdeaPlanFilter(val || "")}
                    />
                  </div>
                  <SegmentControl
                    fit
                    size="xsmall"
                    value={ideaStatusFilter}
                    onChange={(v) =>
                      setIdeaStatusFilter(v as "new" | "queued_hvideo" | "dismissed" | "all")
                    }
                    items={[
                      { label: `Ý tưởng mới (${newIdeasCount})`, value: "new" },
                      { label: "Đã đẩy Hvideo", value: "queued_hvideo" },
                      { label: "Đã bỏ qua", value: "dismissed" },
                      { label: "Tất cả", value: "all" },
                    ]}
                  />
                </div>
                <Button
                  size="xsmall"
                  mode="stroke"
                  variant="neutral"
                  leftIcon={<RefreshIcon className="size-3.5" />}
                  onClick={() => void refreshAll()}
                >
                  Làm mới
                </Button>
              </div>
            </Card>

            {/* Section 1: Self-learned Trend Keywords Pool */}
            <Card variant="surface" padding="md" className="flex flex-col gap-3">
              <div className="flex items-center justify-between border-b border-stroke-soft-200 pb-2">
                <span className="text-section-label font-semibold text-text-strong-950">
                  Từ khóa Trend mới phát hiện ({totalSuggestedCount})
                </span>
                <span className="text-secondary text-text-sub-600">
                  Local LLM tự gom từ các bài viết điểm cao để bạn chọn thêm vào Seed hoặc từ khóa khớp niche
                </span>
              </div>
              {filteredSuggestedPlans.length === 0 ? (
                <div className="rounded-control border border-dashed border-stroke-soft-200 p-4 text-center text-secondary text-text-sub-600">
                  Chưa có từ khóa trend gợi ý mới. Hãy chạy 1 phiên Nuôi Profile với Local LLM để AI tự phát hiện trend.
                </div>
              ) : (
                <div className="flex flex-col gap-3">
                  {filteredSuggestedPlans.map((p) => (
                    <div
                      key={p.id}
                      className="rounded-control border border-stroke-soft-200 bg-bg-weak-50 p-2.5"
                    >
                      <div className="mb-2 flex items-center justify-between gap-2">
                        <span className="text-ui font-semibold text-text-strong-950">
                          {p.name} ({profileById.get(p.profile_id)?.name ?? p.profile_id})
                        </span>
                        <Badge color="information" variant="soft" size="small">
                          {p.suggested_keywords.length} từ khóa mới
                        </Badge>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {p.suggested_keywords.map((kw) => (
                          <div
                            key={kw}
                            className="flex items-center gap-1 rounded-control border border-stroke-soft-200 bg-bg-white-0 px-2 py-1"
                          >
                            <span className="text-ui font-medium text-text-strong-950">{kw}</span>
                            <Button
                              size="2xsmall"
                              mode="stroke"
                              variant="primary"
                              onClick={() => void handleApplySuggestedKeyword(p.id, kw, "seed")}
                            >
                              + Seed
                            </Button>
                            <Button
                              size="2xsmall"
                              mode="stroke"
                              variant="neutral"
                              onClick={() => void handleApplySuggestedKeyword(p.id, kw, "include")}
                            >
                              + Niche
                            </Button>
                            <Button
                              size="2xsmall"
                              mode="ghost"
                              variant="error"
                              onClick={() => void handleApplySuggestedKeyword(p.id, kw, "dismiss")}
                            >
                              Bỏ
                            </Button>
                          </div>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </Card>

            {/* Section 2: Idea Bank */}
            <Card variant="surface" padding="md" className="flex flex-col gap-3">
              <div className="flex items-center justify-between border-b border-stroke-soft-200 pb-2">
                <span className="text-section-label font-semibold text-text-strong-950">
                  Kho Ý Tưởng Nội Dung ({filteredIdeas.length})
                </span>
              </div>
              {filteredIdeas.length === 0 ? (
                <div className="rounded-control border border-dashed border-stroke-soft-200 p-6 text-center text-secondary text-text-sub-600">
                  Chưa có ý tưởng nào trong bộ lọc này. Khi lướt gặp bài/video điểm cao (&gt;= 78đ), Ternary-Bonsai-2.5 sẽ tự tóm tắt Hook &amp; Góc làm lại tại đây.
                </div>
              ) : (
                <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                  {filteredIdeas.map((idea) => {
                    const profName = profileById.get(idea.profile_id)?.name ?? idea.profile_id;
                    const planName = state.plans.find((x) => x.id === idea.plan_id)?.name ?? idea.plan_id;
                    const st = idea.status || "new";
                    return (
                      <div
                        key={idea.id}
                        className="flex flex-col justify-between gap-2.5 rounded-control border border-stroke-soft-200 bg-bg-white-0 p-3"
                      >
                        <div className="flex flex-col gap-1.5">
                          <div className="flex flex-wrap items-center justify-between gap-1.5">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Badge color="primary" variant="soft" size="small">
                                {idea.platform.toUpperCase()}
                              </Badge>
                              <Badge
                                color={idea.score >= 85 ? "success" : "information"}
                                variant="soft"
                                size="small"
                              >
                                {idea.score}đ
                              </Badge>
                              {idea.is_video && (
                                <Badge color="gray" variant="soft" size="small">
                                  Video {idea.video_duration_sec > 0 ? `${Math.round(idea.video_duration_sec)}s` : ""}
                                </Badge>
                              )}
                              {st === "queued_hvideo" && (
                                <Badge color="success" variant="stroke" size="small">
                                  Hvideo {idea.hvideo_project_id != null ? `#${idea.hvideo_project_id}` : "Đã đẩy"}
                                </Badge>
                              )}
                              {st === "dismissed" && (
                                <Badge color="gray" variant="stroke" size="small">
                                  Đã bỏ qua
                                </Badge>
                              )}
                            </div>
                            <span className="text-secondary text-text-sub-600">
                              {formatRelTime(idea.discovered_at_ms)}
                            </span>
                          </div>

                          <div className="text-secondary text-text-sub-600">
                            <b>{planName}</b> | Profile: {profName}
                            {idea.author ? ` | Tác giả: ${idea.author}` : ""}
                          </div>

                          <div className="text-ui font-semibold text-text-strong-950">
                            {idea.hook}
                          </div>

                          {idea.angle && (
                            <div className="text-secondary text-text-sub-600">
                              Góc triển khai: {idea.angle}
                            </div>
                          )}

                          {idea.original_text && (
                            <div className="line-clamp-2 rounded-control bg-bg-weak-50 px-2 py-1 text-secondary text-text-sub-600">
                              {idea.original_text}
                            </div>
                          )}

                          {idea.new_keywords.length > 0 && (
                            <div className="flex flex-wrap gap-1 pt-0.5">
                              {idea.new_keywords.map((k) => (
                                <Badge key={k} color="gray" variant="soft" size="small">
                                  #{k}
                                </Badge>
                              ))}
                            </div>
                          )}
                        </div>

                        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-stroke-soft-200 pt-2">
                          <div className="flex flex-wrap items-center gap-1.5">
                            {idea.source_url && (
                              <Button
                                size="2xsmall"
                                mode="stroke"
                                variant="neutral"
                                leftIcon={<ExternalLinkIcon className="size-3" />}
                                onClick={() => void openUrl(idea.source_url).catch(() => {})}
                              >
                                Mở link gốc
                              </Button>
                            )}
                            {idea.source_url && st !== "queued_hvideo" && (
                              <Button
                                size="2xsmall"
                                mode="filled"
                                variant="primary"
                                isLoading={pushingIdeaId === idea.id}
                                onClick={() => void handlePushIdeaToHvideo(idea.id)}
                              >
                                Đẩy sang Hvideo AutoPilot
                              </Button>
                            )}
                          </div>
                          <div className="flex items-center gap-1">
                            {st !== "dismissed" ? (
                              <Button
                                size="2xsmall"
                                mode="ghost"
                                variant="neutral"
                                onClick={() => void handleIdeaStatus(idea.id, "dismissed")}
                              >
                                Bỏ qua
                              </Button>
                            ) : (
                              <Button
                                size="2xsmall"
                                mode="ghost"
                                variant="primary"
                                onClick={() => void handleIdeaStatus(idea.id, "new")}
                              >
                                Khôi phục
                              </Button>
                            )}
                            <Button
                              size="2xsmall"
                              mode="ghost"
                              variant="error"
                              leftIcon={<DeleteIcon className="size-3" />}
                              onClick={() => void handleDeleteIdea(idea.id)}
                            >
                              Xóa
                            </Button>
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </Card>
          </div>
        )}

        {activeTab === "brain" && (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
            {/* Local LLM Brain Config */}
            <Card variant="surface" padding="md" className="flex flex-col gap-3 lg:col-span-6">
              <div className="flex items-center justify-between border-b border-stroke-soft-200 pb-2">
                <span className="text-section-label font-semibold text-text-strong-950">
                  Local LLM Brain (Chấm điểm & Quyết định giống người)
                </span>
                <Checkbox
                  label="Bật Local LLM"
                  checked={state.settings.llm.enabled}
                  onCheckedChange={(chk) =>
                    setState((s) => ({
                      ...s,
                      settings: { ...s.settings, llm: { ...s.settings.llm, enabled: chk } },
                    }))
                  }
                />
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="flex flex-col gap-1">
                  <span className="text-field-label font-medium text-text-strong-950">Nhà cung cấp Local LLM</span>
                  <Select
                    size="small"
                    value={state.settings.llm.provider}
                    options={[
                      { label: "HLLM Gateway Local (Dùng chung — http://127.0.0.1:11435)", value: "bonsai_local" },
                      { label: "Ollama (http://127.0.0.1:11434)", value: "ollama" },
                      { label: "OpenAI-compatible (LM Studio / llama.cpp)", value: "openai_compat" },
                      { label: "Dùng chung Hvideo LLM", value: "hvideo_shared" },
                    ]}
                    onChange={(val) => {
                      const prov = (val || "bonsai_local") as WarmupLlmProvider;
                      const defaultUrl =
                        prov === "bonsai_local"
                          ? "http://127.0.0.1:11435/v1"
                          : prov === "ollama"
                            ? "http://127.0.0.1:11434"
                            : prov === "openai_compat"
                              ? "http://127.0.0.1:1234/v1"
                              : "";
                      const defaultModel = prov === "bonsai_local" ? "default" : "";
                      setState((s) => ({
                        ...s,
                        settings: {
                          ...s.settings,
                          llm: {
                            ...s.settings.llm,
                            provider: prov,
                            base_url: defaultUrl || s.settings.llm.base_url,
                            model: defaultModel || s.settings.llm.model,
                          },
                        },
                      }));
                    }}
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <span className="text-field-label font-medium text-text-strong-950">Chế độ ra quyết định</span>
                  <Select
                    size="small"
                    value={state.settings.llm.decision_mode}
                    options={[
                      { label: "Hybrid (Rule lọc nhanh + LLM bài cần suy luận)", value: "hybrid" },
                      { label: "LLM tất cả bài viết", value: "llm_all" },
                      { label: "Chỉ quy tắc từ khóa (0ms offline)", value: "rules_only" },
                    ]}
                    onChange={(val) =>
                      setState((s) => ({
                        ...s,
                        settings: {
                          ...s.settings,
                          llm: { ...s.settings.llm, decision_mode: (val || "hybrid") as WarmupDecisionMode },
                        },
                      }))
                    }
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Input
                  label="Base URL"
                  inputSize="small"
                  technical
                  value={state.settings.llm.base_url}
                  onChange={(e) =>
                    setState((s) => ({
                      ...s,
                      settings: { ...s.settings, llm: { ...s.settings.llm, base_url: e.target.value } },
                    }))
                  }
                  placeholder="http://127.0.0.1:11434"
                />
                <Input
                  label="Model (để trống để tự lấy model đầu tiên)"
                  inputSize="small"
                  technical
                  value={state.settings.llm.model}
                  onChange={(e) =>
                    setState((s) => ({
                      ...s,
                      settings: { ...s.settings, llm: { ...s.settings.llm, model: e.target.value } },
                    }))
                  }
                  placeholder="VD: default / bonsai-27b / qwen3:8b"
                />
              </div>

              {llmTestResult && llmTestResult.available_models.length > 0 && (
                <div className="flex flex-col gap-1">
                  <span className="text-field-label font-medium text-text-strong-950">Chọn nhanh model tìm thấy</span>
                  <Select
                    size="small"
                    value={state.settings.llm.model}
                    options={[
                      { label: "-- Tự động chọn --", value: "" },
                      ...llmTestResult.available_models.map((m) => ({ label: m, value: m })),
                    ]}
                    onChange={(val) =>
                      setState((s) => ({
                        ...s,
                        settings: { ...s.settings, llm: { ...s.settings.llm, model: val || "" } },
                      }))
                    }
                  />
                </div>
              )}

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Input
                  label="API Key (tùy chọn)"
                  inputSize="small"
                  secret
                  value={state.settings.llm.api_key}
                  onChange={(e) =>
                    setState((s) => ({
                      ...s,
                      settings: { ...s.settings, llm: { ...s.settings.llm, api_key: e.target.value } },
                    }))
                  }
                />
                <Input
                  label="Timeout (giây)"
                  inputSize="small"
                  type="number"
                  value={String(state.settings.llm.timeout_sec)}
                  onChange={(e) =>
                    setState((s) => ({
                      ...s,
                      settings: {
                        ...s.settings,
                        llm: { ...s.settings.llm, timeout_sec: Number(e.target.value) || 8 },
                      },
                    }))
                  }
                />
              </div>

              <div className="flex flex-wrap items-center gap-2 pt-1">
                <Button
                  size="small"
                  mode="stroke"
                  variant="primary"
                  isLoading={testingLlm}
                  onClick={() => void handleTestLlm()}
                >
                  Kiểm tra kết nối & Tải Models
                </Button>
                {state.settings.llm.provider === "bonsai_local" && (
                  <Button
                    size="small"
                    mode="stroke"
                    variant="neutral"
                    onClick={() =>
                      void stopWarmupLocalLlm()
                        .then((r) => toast.info(r.message))
                        .catch((e) => toast.fail({ title: "Giải phóng VRAM thất bại", detail: e }))
                    }
                  >
                    Giải phóng VRAM (HLLM)
                  </Button>
                )}
                <Button
                  size="small"
                  mode="filled"
                  variant="primary"
                  leftIcon={<SaveIcon className="size-3.5" />}
                  onClick={() => void persistSettings(state.settings)}
                >
                  Lưu cấu hình
                </Button>
              </div>

              {llmTestResult && (
                <div
                  className={cn(
                    "rounded-control border p-2 text-secondary",
                    llmTestResult.ok
                      ? "border-success-base bg-success-lighter text-text-strong-950"
                      : "border-warning-base bg-warning-lighter text-text-strong-950",
                  )}
                >
                  {llmTestResult.message}
                </div>
              )}

              <div className="mt-2 border-t border-stroke-soft-200 pt-3">
                <span className="text-section-label font-semibold text-text-strong-950">
                  Giới hạn chạy song song theo IP & Cửa sổ nền
                </span>
                <div className="mt-2 grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                  <Input
                    label="Max Profile / 1 IP"
                    inputSize="small"
                    type="number"
                    value={String(state.settings.max_concurrent_per_ip)}
                    onChange={(e) =>
                      setState((s) => ({
                        ...s,
                        settings: {
                          ...s.settings,
                          max_concurrent_per_ip: Math.max(1, Math.min(8, Number(e.target.value) || 4)),
                        },
                      }))
                    }
                  />
                  <Input
                    label="Tổng luồng tối đa"
                    inputSize="small"
                    type="number"
                    value={String(state.settings.max_concurrent_total)}
                    onChange={(e) =>
                      setState((s) => ({
                        ...s,
                        settings: {
                          ...s.settings,
                          max_concurrent_total: Math.max(1, Math.min(32, Number(e.target.value) || 16)),
                        },
                      }))
                    }
                  />
                  <Input
                    label="Giờ nghỉ từ"
                    inputSize="small"
                    type="number"
                    value={String(state.settings.quiet_hours_start)}
                    onChange={(e) =>
                      setState((s) => ({
                        ...s,
                        settings: { ...s.settings, quiet_hours_start: Number(e.target.value) || 0 },
                      }))
                    }
                  />
                  <Input
                    label="Giờ nghỉ đến"
                    inputSize="small"
                    type="number"
                    value={String(state.settings.quiet_hours_end)}
                    onChange={(e) =>
                      setState((s) => ({
                        ...s,
                        settings: { ...s.settings, quiet_hours_end: Number(e.target.value) || 6 },
                      }))
                    }
                  />
                </div>
                <div className="mt-2 flex flex-col gap-2">
                  <Checkbox
                    label="Mặc định thu nhỏ cửa sổ trình duyệt (minimized) và tắt âm thanh khi nuôi"
                    checked={state.settings.background_minimized}
                    onCheckedChange={(chk) =>
                      setState((s) => ({
                        ...s,
                        settings: { ...s.settings, background_minimized: chk },
                      }))
                    }
                  />
                  <Checkbox
                    label="Tự đóng trình duyệt Profile sau khi nuôi xong (giữ mở nếu vướng đăng nhập/CAPTCHA hoặc bạn mở sẵn trước đó)"
                    checked={state.settings.auto_close_browser ?? true}
                    onCheckedChange={(chk) =>
                      setState((s) => ({
                        ...s,
                        settings: { ...s.settings, auto_close_browser: chk },
                      }))
                    }
                  />
                  <Checkbox
                    label="Tự yêu cầu HLLM giải phóng VRAM khi tất cả các phiên nuôi hoàn tất"
                    checked={state.settings.auto_stop_bonsai_on_idle ?? true}
                    onCheckedChange={(chk) =>
                      setState((s) => ({
                        ...s,
                        settings: { ...s.settings, auto_stop_bonsai_on_idle: chk },
                      }))
                    }
                  />
                  <Checkbox
                    label="Tự quét ké & cập nhật số liệu Hồ sơ Kênh ngay khi phiên nuôi hoàn tất"
                    checked={state.settings.auto_sync_channels_after_warmup ?? true}
                    onCheckedChange={(chk) =>
                      setState((s) => ({
                        ...s,
                        settings: { ...s.settings, auto_sync_channels_after_warmup: chk },
                      }))
                    }
                  />
                </div>
              </div>
            </Card>

            {/* Skills / Plugins Registry */}
            <Card variant="surface" padding="md" className="flex flex-col gap-3 lg:col-span-6">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stroke-soft-200 pb-2">
                <span className="text-section-label font-semibold text-text-strong-950">
                  Plugin Skills đã nạp ({skills.length})
                </span>
                <Button
                  size="xsmall"
                  mode="stroke"
                  variant="neutral"
                  leftIcon={<RefreshIcon className="size-3.5" />}
                  onClick={() => void listWarmupSkills().then(setSkills).catch(() => {})}
                >
                  Tải lại Skills
                </Button>
              </div>

              {skillsDir && (
                <div className="flex items-center gap-2 rounded-control bg-bg-weak-50 px-2.5 py-2 text-secondary text-text-sub-600">
                  <FolderIcon className="size-4 shrink-0" />
                  <span className="truncate">
                    Thư mục Custom Drop-in Skills: <code className="font-mono">{skillsDir}</code>
                  </span>
                </div>
              )}

              <div className="flex flex-col gap-2">
                {skills.map((sk) => {
                  const disabled = state.settings.disabled_skills.includes(sk.id);
                  return (
                    <div
                      key={sk.id}
                      className="flex flex-col gap-1.5 rounded-control border border-stroke-soft-200 bg-bg-white-0 p-3"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-ui font-semibold text-text-strong-950">{sk.name}</span>
                          <Badge color="primary" variant="soft" size="small">
                            {sk.platform.toUpperCase()}
                          </Badge>
                          <Badge color={sk.source === "custom" ? "information" : "gray"} variant="soft" size="small">
                            {sk.source === "custom" ? "Custom Plugin" : "Built-in"} v{sk.version}
                          </Badge>
                        </div>
                        <Checkbox
                          label={disabled ? "Đang tắt" : "Đang bật"}
                          checked={!disabled}
                          onCheckedChange={(chk) => {
                            const nextDisabled = chk
                              ? state.settings.disabled_skills.filter((id) => id !== sk.id)
                              : Array.from(new Set([...state.settings.disabled_skills, sk.id]));
                            void persistSettings({ ...state.settings, disabled_skills: nextDisabled });
                          }}
                        />
                      </div>
                      <p className="text-secondary text-text-sub-600">{sk.description}</p>
                      <div className="flex flex-wrap gap-1">
                        {sk.capabilities.map((cap) => (
                          <Badge key={cap} color="gray" variant="soft" size="small">
                            {cap}
                          </Badge>
                        ))}
                      </div>
                    </div>
                  );
                })}
              </div>
            </Card>
          </div>
        )}

        {activeTab === "history" && (
          <Card variant="surface" padding="md">
            <div className="mb-3 flex items-center justify-between border-b border-stroke-soft-200 pb-2">
              <span className="text-section-label font-semibold text-text-strong-950">
                Lịch sử 50 phiên nuôi gần nhất
              </span>
            </div>
            {state.recent_runs.length === 0 ? (
              <div className="py-8 text-center text-secondary text-text-sub-600">
                Chưa có phiên nào được ghi nhận.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-secondary">
                  <thead>
                    <tr className="border-b border-stroke-soft-200 text-text-sub-600">
                      <th className="py-2 pr-3">Plan / Profile</th>
                      <th className="py-2 pr-3">Chế độ</th>
                      <th className="py-2 pr-3">Trạng thái</th>
                      <th className="py-2 pr-3">Xem</th>
                      <th className="py-2 pr-3">Video</th>
                      <th className="py-2 pr-3">Khớp</th>
                      <th className="py-2 pr-3">Like</th>
                      <th className="py-2 pr-3">LLM</th>
                      <th className="py-2">Kết quả</th>
                    </tr>
                  </thead>
                  <tbody>
                    {state.recent_runs.map((r) => (
                      <tr key={r.id} className="border-b border-stroke-soft-200/60">
                        <td className="py-2 pr-3 font-medium text-text-strong-950">
                          {r.plan_name} ({profileById.get(r.profile_id)?.name ?? r.profile_id})
                        </td>
                        <td className="py-2 pr-3">{r.dry_run ? "Dry-run" : "Live"}</td>
                        <td className="py-2 pr-3">
                          <Badge color={statusBadgeColor(r.status)} variant="soft" size="small">
                            {r.status}
                          </Badge>
                        </td>
                        <td className="py-2 pr-3">{r.viewed}</td>
                        <td className="py-2 pr-3">{r.watched_videos}</td>
                        <td className="py-2 pr-3">{r.matched}</td>
                        <td className="py-2 pr-3">{r.liked}</td>
                        <td className="py-2 pr-3">{r.llm_calls}</td>
                        <td className="py-2 text-text-sub-600">{r.message}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        )}
      </PageBody>
    </>
  );
}
