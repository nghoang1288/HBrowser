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
import { toast } from "../../shared/model/toast";
import {
  AddIcon,
  AlertIcon,
  DeleteIcon,
  EditIcon,
  ExternalLinkIcon,
  EyeIcon,
  EyeOffIcon,
  NavPatchLogIcon,
  PauseIcon,
  PlayIcon,
  RefreshIcon,
  SaveIcon,
  StopIcon,
  SyncIcon,
} from "../../shared/icons";
import {
  ALL_PLATFORMS,
  ALL_SCOUT_PLATFORMS,
  clearScoutCandidates,
  controlHvideoJob,
  deleteScoutCampaign,
  getScoutState,
  listHvideoJobs,
  pushScoutCandidates,
  saveScoutCampaign,
  saveScoutSettings,
  setScoutBrowserVisibility,
  shutdownHvideoServer,
  suggestScoutStrategy,
  type HvideoJobSummary,
  type HvideoJobsSnapshot,
  type PublishMode,
  type PublisherConfig,
  type ScoutCampaign,
  type ScoutCandidate,
  type ScoutHvideoHealth,
  type ScoutPlatformId,
  type ScoutSettings,
  type ScoutState,
  type ScoutStrategySuggestion,
} from "./api";

export type ScoutLogItem = {
  id: number;
  ts: string;
  platform: string;
  message: string;
};

export type CaptchaAlertInfo = {
  campaignId?: string;
  platform?: string;
  message: string;
};

export type RunningCampaignInfo = {
  dryRun: boolean;
  startedAtMs: number;
  estimatedTotalSec: number;
  stepBadge: string;
  stepText: string;
  percent: number;
};

type ScoutPanelProps = {
  scoutState: ScoutState;
  setScoutState: React.Dispatch<React.SetStateAction<ScoutState>>;
  hvideoHealth: ScoutHvideoHealth | null;
  config: PublisherConfig;
  profiles: { id: string; name: string }[];
  runningCampaigns?: Record<string, RunningCampaignInfo>;
  captchaAlert?: CaptchaAlertInfo | null;
  onDismissCaptchaAlert?: () => void;
  syncingPipeline: boolean;
  scoutLogs: ScoutLogItem[];
  onCheckHvideo: () => Promise<void>;
  onRunCampaign: (campaignId: string, dryRun?: boolean) => Promise<void>;
  onCancelScout: (campaignId?: string) => Promise<void>;
  onSyncPipeline: () => Promise<void>;
  onRefreshOutbox: () => Promise<void>;
};

function createEmptyCampaign(config: PublisherConfig): ScoutCampaign {
  const firstPreset = config.niche_presets[0];
  return {
    id: "",
    name: "Chiến dịch Niche mới",
    niche_preset_id: firstPreset?.id ?? "",
    profile_id: firstPreset?.default_profile_id ?? config.default_profile_id ?? "",
    platforms: ["tiktok", "douyin", "youtube"],
    keywords: [],
    channel_urls: [],
    min_viral_score: 75,
    max_per_run: 3,
    interval_minutes: 60,
    auto_push_hvideo: true,
    auto_schedule_publish: true,
    target_publish_platforms: ["tiktok", "youtube", "facebook"],
    max_age_hours: 168,
    max_duration_sec: 600,
    per_source_limit: 12,
    enabled: true,
    last_run_ms: 0,
    auto_ai_keywords: true,
    last_ai_summary: "",
    trending_angles: [],
    target_lang: "vi",
    avoid_same_platform_repost: true,
    highlight_mode: true,
    tts_engine: "",
  };
}

function formatShortDate(tsSec?: number): string {
  if (!tsSec || !Number.isFinite(tsSec) || tsSec <= 0) return "";
  const d = new Date(tsSec * 1000);
  const dd = String(d.getDate()).padStart(2, "0");
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const yyyy = d.getFullYear();
  return `${dd}/${mm}/${yyyy}`;
}

function formatCompactNum(n: number): string {
  if (!n || n <= 0) return "0";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(Math.round(n));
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

function scoreColor(score: number): BadgeColor {
  if (score >= 80) return "success";
  if (score >= 60) return "warning";
  return "gray";
}

function candidateStatusMeta(c: ScoutCandidate): { label: string; color: BadgeColor } {
  switch (c.status) {
    case "published":
      return { label: c.hvideo_project_id ? `Đã đăng (#${c.hvideo_project_id})` : "Đã đăng", color: "success" };
    case "scheduled":
      return { label: c.hvideo_project_id ? `Đã lên lịch (#${c.hvideo_project_id})` : "Đã lên lịch", color: "success" };
    case "ready_outbox":
      return { label: `Sẵn Outbox (#${c.hvideo_project_id ?? "?"})`, color: "information" };
    case "rendering":
      return { label: `Hvideo đang làm (#${c.hvideo_project_id ?? "?"})`, color: "primary" };
    case "paused":
      return { label: `Tạm dừng (#${c.hvideo_project_id ?? "?"})`, color: "warning" };
    case "queued_hvideo":
      return { label: `Đã gửi Hvideo (#${c.hvideo_project_id ?? "?"})`, color: "information" };
    case "failed":
      return { label: "Lỗi xử lý", color: "error" };
    default:
      return { label: "Mới quét", color: "gray" };
  }
}

function isCandidateAlreadyPushed(c: ScoutCandidate): boolean {
  return (
    c.status === "queued_hvideo" ||
    c.status === "rendering" ||
    c.status === "paused" ||
    c.status === "ready_outbox" ||
    c.status === "scheduled" ||
    c.status === "published"
  );
}

function hvideoStageLabel(status: string, stage: number): string {
  switch (status) {
    case "queued":
      return "Chờ xử lý";
    case "downloading":
      return "Tải video";
    case "separating":
      return "Tách âm";
    case "transcribing":
      return "Nhận giọng";
    case "ocr_scanning":
      return "Quét sub";
    case "translating":
      return "Dịch & AI";
    case "synthesizing":
      return "Lồng tiếng";
    case "mixing":
      return "Trộn âm";
    case "rendering":
      return "Render";
    case "publishing":
      return "Đóng gói";
    case "paused":
      return stage > 0 ? `Tạm dừng (Trạm ${stage}/8)` : "Tạm dừng";
    case "qa_needs_review":
      return "Chờ duyệt QA";
    case "published":
    case "ready":
      return "Hoàn tất";
    case "failed":
    case "error":
      return "Lỗi xử lý";
    default:
      return stage > 0 ? `Trạm ${stage}/8` : status || "Đang chờ";
  }
}

function hvideoJobBadgeColor(status: string, isActive: boolean): BadgeColor {
  if (isActive) return "primary";
  switch (status) {
    case "paused":
      return "warning";
    case "qa_needs_review":
      return "information";
    case "published":
    case "ready":
      return "success";
    case "failed":
    case "error":
      return "error";
    default:
      return "gray";
  }
}

function formatShortDuration(sec?: number | null): string {
  if (sec == null || !Number.isFinite(sec) || sec <= 0) return "";
  const total = Math.round(sec);
  if (total < 60) return `${total}s`;
  const mins = Math.floor(total / 60);
  const rem = total % 60;
  return `${mins}m${rem > 0 ? `${String(rem).padStart(2, "0")}s` : ""}`;
}

function verdictLabel(verdict: string): { label: string; color: BadgeColor } {
  switch (verdict) {
    case "must_make":
      return { label: "Nên làm ngay", color: "success" };
    case "promising":
      return { label: "Tiềm năng", color: "information" };
    case "skip":
      return { label: "Bỏ qua", color: "gray" };
    default:
      return { label: "Chờ chấm", color: "gray" };
  }
}

export function ScoutPanel({
  scoutState,
  setScoutState,
  hvideoHealth,
  config,
  profiles,
  runningCampaigns = {},
  captchaAlert = null,
  onDismissCaptchaAlert,
  syncingPipeline,
  scoutLogs,
  onCheckHvideo,
  onRunCampaign,
  onCancelScout,
  onSyncPipeline,
  onRefreshOutbox,
}: ScoutPanelProps) {
  const [settingsDraft, setSettingsDraft] = useState<ScoutSettings>(scoutState.settings);
  const [editingCamp, setEditingCamp] = useState<ScoutCampaign | null>(null);
  const [keywordsText, setKeywordsText] = useState("");
  const [channelsText, setChannelsText] = useState("");
  const [suggesting, setSuggesting] = useState(false);
  const [strategyPreview, setStrategyPreview] = useState<ScoutStrategySuggestion | null>(null);

  const [filterCampId, setFilterCampId] = useState("");
  const [filterPlat, setFilterPlat] = useState("");
  const [filterStatus, setFilterStatus] = useState("");
  const [sortBy, setSortBy] = useState<"viral" | "newest" | "oldest">("viral");
  const [quickPickCount, setQuickPickCount] = useState<number>(18);
  const [pushOldestFirst, setPushOldestFirst] = useState<boolean>(true);
  const [selectedIds, setSelectedIds] = useState<Record<string, boolean>>({});
  const [pushingMap, setPushingMap] = useState<Record<string, boolean>>({});
  const [bulkPushing, setBulkPushing] = useState(false);
  const [browserVisibleMap, setBrowserVisibleMap] = useState<Record<string, boolean>>({});
  const [togglingProfileId, setTogglingProfileId] = useState<string | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const [hvideoJobs, setHvideoJobs] = useState<HvideoJobsSnapshot | null>(null);
  const [jobsCollapsed, setJobsCollapsed] = useState(false);
  const [showAllJobs, setShowAllJobs] = useState(false);
  const [jobBusyMap, setJobBusyMap] = useState<Record<number, boolean>>({});
  const [confirmDeleteJobId, setConfirmDeleteJobId] = useState<number | null>(null);
  const [confirmShutdown, setConfirmShutdown] = useState(false);
  const [shuttingDownHvideo, setShuttingDownHvideo] = useState(false);

  const inFlightPushRef = useRef<Set<string>>(new Set());
  const pushWatchUntilRef = useRef<number>(0);
  const prevActiveCountRef = useRef<number>(0);

  const runningIds = Object.keys(runningCampaigns);
  const anyRunning = runningIds.length > 0;
  const prevAnyRunningRef = useRef<boolean>(false);

  const refreshHvideoJobs = useCallback(async () => {
    try {
      const snap = await listHvideoJobs();
      const prevActive = prevActiveCountRef.current;
      prevActiveCountRef.current = snap.active_count;
      setHvideoJobs(snap);
      if (prevActive > 0 && snap.active_count === 0) {
        void onSyncPipeline();
        void onRefreshOutbox();
        void getScoutState().then(setScoutState).catch(() => {});
      }
    } catch {
      // Ignore transient poll errors while Hvideo starts or stops
    }
  }, [onSyncPipeline, onRefreshOutbox, setScoutState]);

  useEffect(() => {
    void refreshHvideoJobs();
  }, [refreshHvideoJobs, hvideoHealth?.online]);

  useEffect(() => {
    if (prevAnyRunningRef.current && !anyRunning) {
      pushWatchUntilRef.current = Date.now() + 12_000;
      void refreshHvideoJobs();
    }
    prevAnyRunningRef.current = anyRunning;
  }, [anyRunning, refreshHvideoJobs]);

  const shouldPollHvideo = Boolean(
    (hvideoJobs?.online && hvideoJobs.active_count > 0) ||
      scoutState.candidates.some((c) => c.status === "queued_hvideo" || c.status === "rendering") ||
      Date.now() < pushWatchUntilRef.current,
  );

  useEffect(() => {
    if (!shouldPollHvideo) return;
    const timer = setInterval(() => {
      void refreshHvideoJobs();
    }, 3500);
    return () => clearInterval(timer);
  }, [shouldPollHvideo, refreshHvideoJobs]);

  useEffect(() => {
    if (confirmDeleteJobId == null) return;
    const t = setTimeout(() => setConfirmDeleteJobId(null), 4000);
    return () => clearTimeout(t);
  }, [confirmDeleteJobId]);

  useEffect(() => {
    if (!confirmShutdown) return;
    const t = setTimeout(() => setConfirmShutdown(false), 4000);
    return () => clearTimeout(t);
  }, [confirmShutdown]);

  useEffect(() => {
    if (!anyRunning) return;
    setNowMs(Date.now());
    const id = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(id);
  }, [anyRunning]);

  const resolveCampaignProfileId = (camp?: ScoutCampaign | null): string => {
    if (!camp) return config.default_profile_id?.trim() || "";
    const preset = config.niche_presets.find((n) => n.id === camp.niche_preset_id);
    return (
      camp.profile_id?.trim() ||
      preset?.default_profile_id?.trim() ||
      config.default_profile_id?.trim() ||
      ""
    );
  };

  useEffect(() => {
    if (!captchaAlert) return;
    const camp = captchaAlert.campaignId
      ? scoutState.campaigns.find((c) => c.id === captchaAlert.campaignId)
      : undefined;
    const pid =
      camp?.profile_id?.trim() ||
      config.niche_presets.find((n) => n.id === camp?.niche_preset_id)?.default_profile_id?.trim() ||
      config.default_profile_id?.trim() ||
      "";
    if (pid) {
      setBrowserVisibleMap((prev) => ({ ...prev, [pid]: true }));
    }
  }, [captchaAlert, scoutState.campaigns, config]);

  const launchCampaignRun = (camp: ScoutCampaign, dryRun: boolean) => {
    const pid = resolveCampaignProfileId(camp);
    const conflictingCampId = pid
      ? runningIds.find((rid) => {
          if (rid === camp.id) return false;
          const other = scoutState.campaigns.find((c) => c.id === rid);
          return resolveCampaignProfileId(other) === pid;
        })
      : undefined;
    if (conflictingCampId) {
      const otherName = scoutState.campaigns.find((c) => c.id === conflictingCampId)?.name || conflictingCampId;
      toast.warn({
        title: "Profile đang bận ở chiến dịch khác",
        detail: `Chiến dịch "${otherName}" đang dùng chung Profile này. Hãy chọn Profile khác để chạy song song.`,
      });
      return;
    }
    if (pid) {
      setBrowserVisibleMap((prev) => ({ ...prev, [pid]: false }));
    }
    void onRunCampaign(camp.id, dryRun);
  };

  const handleToggleBrowserVisibility = async (profileId: string, nextVisible: boolean) => {
    if (!profileId) return;
    setTogglingProfileId(profileId);
    try {
      const stateStr = await setScoutBrowserVisibility(profileId, nextVisible);
      const isVis = stateStr === "normal";
      setBrowserVisibleMap((prev) => ({ ...prev, [profileId]: isVis }));
      toast.ok(isVis ? "Đã hiện cửa sổ trình duyệt Profile" : "Đã thu nhỏ cửa sổ trình duyệt");
    } catch (e) {
      toast.fail({ title: "Không điều chỉnh được cửa sổ trình duyệt", detail: e });
    } finally {
      setTogglingProfileId(null);
    }
  };

  const handleRunAllEnabled = () => {
    const idleTargets = scoutState.campaigns.filter((c) => c.enabled && !runningCampaigns[c.id]);
    if (idleTargets.length === 0) {
      toast.info("Không có chiến dịch đang bật nào đang rảnh để chạy.");
      return;
    }
    const launchedProfiles = new Set<string>();
    for (const camp of idleTargets) {
      const pid = resolveCampaignProfileId(camp);
      const conflictRunning = pid
        ? runningIds.some((rid) => resolveCampaignProfileId(scoutState.campaigns.find((c) => c.id === rid)) === pid) ||
          launchedProfiles.has(pid)
        : false;
      if (conflictRunning) continue;
      if (pid) {
        launchedProfiles.add(pid);
        setBrowserVisibleMap((prev) => ({ ...prev, [pid]: false }));
      }
      void onRunCampaign(camp.id, false);
    }
  };

  const handleToggleCampaignEnabled = async (camp: ScoutCampaign, enabled: boolean) => {
    try {
      const next = await saveScoutCampaign({ ...camp, enabled });
      setScoutState(next);
      toast.ok(enabled ? `Đã bật tự chạy cho "${camp.name}"` : `Đã tắt tự chạy cho "${camp.name}"`);
    } catch (e) {
      toast.fail({ title: "Không cập nhật được trạng thái chiến dịch", detail: e });
    }
  };

  // Keep local settings draft aligned when parent reloads fresh state
  const currentSettings = settingsDraft.hvideo_url ? settingsDraft : scoutState.settings;

  const profileOptions = useMemo(
    () => [
      { label: "-- Mặc định theo Publisher / Niche --", value: "" },
      ...profiles.map((p) => ({ label: p.name, value: p.id })),
    ],
    [profiles],
  );

  const nicheOptions = useMemo(
    () => [
      { label: "-- Không gắn Preset Niche --", value: "" },
      ...config.niche_presets.map((n) => ({ label: n.name, value: n.id })),
    ],
    [config.niche_presets],
  );

  const filteredCandidates = useMemo(() => {
    return scoutState.candidates
      .filter((c) => {
        if (filterCampId && c.campaign_id !== filterCampId) return false;
        if (filterPlat && c.platform !== filterPlat) return false;
        if (filterStatus && c.status !== filterStatus) return false;
        return true;
      })
      .sort((a, b) => {
        if (sortBy === "newest") {
          return (
            (b.published_at || 0) - (a.published_at || 0) ||
            (b.discovered_at_ms || 0) - (a.discovered_at_ms || 0)
          );
        }
        if (sortBy === "oldest") {
          const ta =
            a.published_at && a.published_at > 0 ? a.published_at : Number.MAX_SAFE_INTEGER;
          const tb =
            b.published_at && b.published_at > 0 ? b.published_at : Number.MAX_SAFE_INTEGER;
          return ta - tb || (a.discovered_at_ms || 0) - (b.discovered_at_ms || 0);
        }
        return (b.viral_score || 0) - (a.viral_score || 0) || (b.views || 0) - (a.views || 0);
      });
  }, [scoutState.candidates, filterCampId, filterPlat, filterStatus, sortBy]);

  const checkedList = useMemo(
    () => filteredCandidates.filter((c) => selectedIds[c.id]),
    [filteredCandidates, selectedIds],
  );

  const persistSettings = async (next: ScoutSettings) => {
    setSettingsDraft(next);
    try {
      const saved = await saveScoutSettings(next);
      setScoutState((prev) => ({ ...prev, settings: saved }));
      toast.ok("Đã lưu cấu hình Auto-Pipeline & Hvideo");
      void onCheckHvideo();
    } catch (e) {
      toast.fail({ title: "Không lưu được cấu hình AI Scout", detail: e });
    }
  };

  const openEditor = (camp?: ScoutCampaign) => {
    const target = camp
      ? {
          ...camp,
          auto_ai_keywords: camp.auto_ai_keywords ?? true,
          target_lang: camp.target_lang || "vi",
          max_duration_sec: camp.max_duration_sec ?? 600,
          per_source_limit: camp.per_source_limit ?? 12,
          highlight_mode: camp.highlight_mode ?? true,
          tts_engine: camp.tts_engine ?? "",
        }
      : createEmptyCampaign(config);
    setEditingCamp(target);
    setKeywordsText(target.keywords.join("\n"));
    setChannelsText(target.channel_urls.join("\n"));
    setStrategyPreview(null);
  };

  const handleSuggestStrategy = async () => {
    if (!editingCamp) return;
    setSuggesting(true);
    try {
      const res = await suggestScoutStrategy({
        ...editingCamp,
        keywords: keywordsText
          .split(/\r?\n/)
          .map((s) => s.trim())
          .filter(Boolean),
        channel_urls: channelsText
          .split(/\r?\n/)
          .map((s) => s.trim())
          .filter(Boolean),
      });
      setStrategyPreview(res);

      const mergeLines = (existingRaw: string, incoming: string[]) => {
        const existing = existingRaw
          .split(/\r?\n/)
          .map((s) => s.trim())
          .filter(Boolean);
        const seen = new Set(existing.map((x) => x.toLowerCase()));
        for (const item of incoming) {
          const clean = item.trim();
          if (clean && !seen.has(clean.toLowerCase())) {
            seen.add(clean.toLowerCase());
            existing.push(clean);
          }
        }
        return existing.join("\n");
      };

      setKeywordsText((prev) => mergeLines(prev, res.keywords));
      setChannelsText((prev) => mergeLines(prev, res.competitor_channels));
      setEditingCamp((prev) =>
        prev
          ? {
              ...prev,
              last_ai_summary: res.summary,
              trending_angles: res.trending_angles,
            }
          : prev,
      );
      toast.ok(
        `AI đã tìm thấy ${res.keywords.length} từ khóa & ${res.competitor_channels.length} kênh đối thủ`,
      );
    } catch (e) {
      toast.fail({ title: "AI chưa phân tích được Niche / Lịch sử", detail: e });
    } finally {
      setSuggesting(false);
    }
  };

  const handleSaveCampaign = async () => {
    if (!editingCamp) return;
    const name = editingCamp.name.trim();
    if (!name) {
      toast.err("Nhập tên chiến dịch Niche trước khi lưu");
      return;
    }
    const keywords = keywordsText
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
    const channel_urls = channelsText
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!editingCamp.auto_ai_keywords && keywords.length === 0 && channel_urls.length === 0) {
      toast.err("Cần nhập ít nhất 1 từ khóa hoặc bật AI tự tìm từ khóa");
      return;
    }
    try {
      const next = await saveScoutCampaign({
        ...editingCamp,
        name,
        keywords,
        channel_urls,
        min_viral_score: Math.max(0, Math.min(100, Number(editingCamp.min_viral_score) || 75)),
        max_per_run: Math.max(1, Math.min(30, Number(editingCamp.max_per_run) || 3)),
        interval_minutes: Math.max(5, Number(editingCamp.interval_minutes) || 60),
        max_duration_sec: Math.max(30, Math.min(900, Number(editingCamp.max_duration_sec ?? 600) || 600)),
        per_source_limit: Math.max(1, Math.min(100, Number(editingCamp.per_source_limit ?? 12) || 12)),
        highlight_mode: editingCamp.highlight_mode ?? true,
        tts_engine: (editingCamp.tts_engine || "").trim(),
      });
      setScoutState(next);
      setEditingCamp(null);
      toast.ok(`Đã lưu chiến dịch "${name}"`);
    } catch (e) {
      toast.fail({ title: "Không lưu được chiến dịch Niche", detail: e });
    }
  };

  const handleDeleteCampaign = async (camp: ScoutCampaign) => {
    try {
      const next = await deleteScoutCampaign(camp.id);
      setScoutState(next);
      if (editingCamp?.id === camp.id) setEditingCamp(null);
      toast.ok(`Đã xóa chiến dịch "${camp.name}"`);
    } catch (e) {
      toast.fail({ title: "Không xóa được chiến dịch", detail: e });
    }
  };

  const handleQuickSelectTopN = () => {
    const n = Math.max(1, Math.min(100, Number(quickPickCount) || 18));
    const targets = filteredCandidates.filter((c) => !isCandidateAlreadyPushed(c)).slice(0, n);
    if (targets.length === 0) {
      toast.info("Không còn video mới chưa đẩy trong bộ lọc hiện tại.");
      return;
    }
    const nextMap: Record<string, boolean> = {};
    for (const c of targets) nextMap[c.id] = true;
    setSelectedIds(nextMap);
    const orderHint =
      sortBy === "oldest" ? " (từ cũ → mới)" : sortBy === "newest" ? " (mới nhất)" : "";
    toast.ok(`Đã chọn ${targets.length} video chưa đẩy${orderHint}`);
  };

  const handlePushCandidates = async (cands: ScoutCandidate[], isBulk = false) => {
    if (cands.length === 0) return;
    const rawPushable = cands.filter(
      (c) => !isCandidateAlreadyPushed(c) && !inFlightPushRef.current.has(c.id),
    );
    if (rawPushable.length === 0) {
      toast.warn({
        title: "Chống đẩy trùng",
        detail:
          "Video đã được đẩy sang Hvideo trước đó. Nếu muốn làm lại, hãy Hủy/Xóa project tương ứng ở thanh Tiến trình Hvideo phía trên.",
      });
      return;
    }
    const pushable =
      isBulk && pushOldestFirst && rawPushable.length > 1
        ? [...rawPushable].sort((a, b) => {
            const ta =
              a.published_at && a.published_at > 0 ? a.published_at : Number.MAX_SAFE_INTEGER;
            const tb =
              b.published_at && b.published_at > 0 ? b.published_at : Number.MAX_SAFE_INTEGER;
            return ta - tb || (a.discovered_at_ms || 0) - (b.discovered_at_ms || 0);
          })
        : rawPushable;

    const ids = pushable.map((c) => c.id);
    for (const id of ids) inFlightPushRef.current.add(id);
    setPushingMap((prev) => {
      const next = { ...prev };
      for (const id of ids) next[id] = true;
      return next;
    });
    if (isBulk) setBulkPushing(true);
    try {
      const campaignId = pushable[0].campaign_id || scoutState.campaigns[0]?.id || "manual";
      const res = await pushScoutCandidates(campaignId, ids, false);
      setScoutState(res.state);
      setSelectedIds((prev) => {
        const copy = { ...prev };
        for (const c of cands) delete copy[c.id];
        return copy;
      });
      pushWatchUntilRef.current = Date.now() + 15_000;
      const clientSkipped = cands.length - pushable.length;
      const totalSkipped = res.skipped_duplicates + clientSkipped;
      if (res.pushed_count > 0 && totalSkipped > 0) {
        toast.ok(
          `Đã đẩy ${res.pushed_count} video sang Hvideo (bỏ qua ${totalSkipped} video đã có)`,
        );
      } else if (res.pushed_count > 0) {
        toast.ok(`Đã đẩy ${res.pushed_count} video sang Hvideo AutoPilot ngầm`);
      } else if (totalSkipped > 0) {
        toast.warn({
          title: `Đã bỏ qua ${totalSkipped} video trùng`,
          detail: "Các video này đã có Project trên Hvideo AutoPilot.",
        });
      }
      if (res.errors.length > 0 && res.pushed_count === 0 && totalSkipped === 0) {
        toast.fail({ title: "Không đẩy được video sang Hvideo", detail: res.errors.join("; ") });
      }
      void refreshHvideoJobs();
      void onCheckHvideo();
      void onRefreshOutbox();
    } catch (e) {
      toast.fail({ title: "Không đẩy được video sang Hvideo", detail: e });
    } finally {
      for (const id of ids) inFlightPushRef.current.delete(id);
      setPushingMap((prev) => {
        const copy = { ...prev };
        for (const id of ids) delete copy[id];
        return copy;
      });
      if (isBulk) setBulkPushing(false);
    }
  };

  const handleControlHvideoJob = async (
    projectId: number,
    action: "pause" | "resume" | "delete" | "pause_all",
  ) => {
    setJobBusyMap((prev) => ({ ...prev, [projectId]: true }));
    try {
      const res = await controlHvideoJob(projectId, action);
      if (res.state) {
        setScoutState(res.state);
      }
      if (action === "delete") {
        setConfirmDeleteJobId(null);
      }
      if (action === "pause" || action === "pause_all" || action === "resume") {
        pushWatchUntilRef.current = Date.now() + 6_000;
      }
      toast.ok(res.message);
      await refreshHvideoJobs();
      void onCheckHvideo();
      if (action === "delete") {
        void onRefreshOutbox();
      }
    } catch (e) {
      toast.fail({ title: "Thao tác Hvideo thất bại", detail: e });
    } finally {
      setJobBusyMap((prev) => {
        const copy = { ...prev };
        delete copy[projectId];
        return copy;
      });
    }
  };

  const handleShutdownHvideo = async () => {
    setShuttingDownHvideo(true);
    try {
      const res = await shutdownHvideoServer();
      setConfirmShutdown(false);
      pushWatchUntilRef.current = 0;
      toast.ok(res.message);
      await refreshHvideoJobs();
      await onCheckHvideo();
      try {
        const latest = await getScoutState();
        setScoutState(latest);
      } catch {
        // Ignore fallback reload error
      }
    } catch (e) {
      toast.fail({ title: "Không tắt được Hvideo Server", detail: e });
    } finally {
      setShuttingDownHvideo(false);
    }
  };

  const handleClearCandidates = async () => {
    try {
      const next = await clearScoutCandidates(filterCampId || null);
      setScoutState(next);
      setSelectedIds({});
      toast.ok("Đã dọn danh sách ứng viên");
    } catch (e) {
      toast.fail({ title: "Không xóa được danh sách ứng viên", detail: e });
    }
  };

  const captchaCamp = captchaAlert?.campaignId
    ? scoutState.campaigns.find((c) => c.id === captchaAlert.campaignId)
    : undefined;
  const captchaProfileId = captchaAlert ? resolveCampaignProfileId(captchaCamp) : "";
  const hasIdleEnabled = scoutState.campaigns.some((c) => c.enabled && !runningCampaigns[c.id]);

  const isHvideoOnline = hvideoJobs?.online ?? hvideoHealth?.online ?? false;
  const hvideoActiveCount = hvideoJobs?.active_count ?? 0;
  const hvideoPausedCount = hvideoJobs?.paused_count ?? 0;
  const hvideoTotalCount = hvideoJobs?.total_count ?? hvideoHealth?.project_count ?? 0;

  const hvideoJobsById = useMemo(() => {
    const map = new Map<number, HvideoJobSummary>();
    for (const j of hvideoJobs?.jobs ?? []) {
      map.set(j.id, j);
    }
    return map;
  }, [hvideoJobs]);

  const visibleHvideoJobs = useMemo(() => {
    const all = hvideoJobs?.jobs ?? [];
    if (showAllJobs) return all;
    const priority = all.filter(
      (j) => j.is_active || j.status === "paused" || j.status === "qa_needs_review",
    );
    const rest = all
      .filter((j) => !(j.is_active || j.status === "paused" || j.status === "qa_needs_review"))
      .slice(0, priority.length > 0 ? 3 : 5);
    return [...priority, ...rest];
  }, [hvideoJobs, showAllJobs]);

  const pushableChecked = useMemo(
    () => checkedList.filter((c) => !isCandidateAlreadyPushed(c)),
    [checkedList],
  );

  return (
    <div className="flex flex-col gap-4">
      {captchaAlert && (
        <Card
          variant="surface"
          padding="sm"
          className="flex flex-wrap items-center justify-between gap-3 border-warning-base bg-warning-lighter/30"
        >
          <div className="flex min-w-0 flex-1 items-start gap-2.5">
            <AlertIcon className="mt-0.5 size-4 shrink-0 text-warning-base" />
            <div className="min-w-0 flex-1">
              <div className="text-ui font-semibold text-text-strong-950">
                Cần giải CAPTCHA thủ công
                {captchaAlert.platform ? ` (${captchaAlert.platform.toUpperCase()})` : ""}
              </div>
              <div className="text-secondary text-text-sub-600">{captchaAlert.message}</div>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {captchaProfileId && (
              <Button
                size="xsmall"
                mode="filled"
                variant="primary"
                leftIcon={<EyeIcon className="size-3.5" />}
                isLoading={togglingProfileId === captchaProfileId}
                onClick={() => void handleToggleBrowserVisibility(captchaProfileId, true)}
              >
                Hiện cửa sổ trình duyệt
              </Button>
            )}
            {onDismissCaptchaAlert && (
              <Button size="xsmall" mode="stroke" variant="neutral" onClick={onDismissCaptchaAlert}>
                Ẩn thông báo
              </Button>
            )}
          </div>
        </Card>
      )}

      {/* Top Bar: Hvideo Bridge + Live Monitor + 100% Closed-Loop Auto-Pipeline Controls */}
      <Card variant="surface" padding="md" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <NavPatchLogIcon className="size-3.5 text-primary-text" />
            <span className="text-section-label font-semibold text-text-strong-950">
              Dây chuyền khép kín: AI Scout ➔ Hvideo AutoPilot ➔ HBrowser Auto-Schedule
            </span>
            <Badge
              size="small"
              color={
                !isHvideoOnline
                  ? "warning"
                  : hvideoActiveCount > 0
                    ? "primary"
                    : hvideoPausedCount > 0
                      ? "warning"
                      : "success"
              }
            >
              {!isHvideoOnline
                ? "Hvideo đang tắt (tự mở khi cần)"
                : hvideoActiveCount > 0
                  ? `Hvideo Online · ${hvideoActiveCount} đang chạy`
                  : hvideoPausedCount > 0
                    ? `Hvideo Online · ${hvideoPausedCount} tạm dừng`
                    : `Hvideo Online (${hvideoTotalCount} projects)`}
            </Badge>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {isHvideoOnline && hvideoActiveCount > 0 && (
              <Button
                size="xsmall"
                mode="stroke"
                variant="neutral"
                leftIcon={<PauseIcon className="size-3.5" />}
                isLoading={!!jobBusyMap[0]}
                onClick={() => void handleControlHvideoJob(0, "pause_all")}
              >
                Tạm dừng hết
              </Button>
            )}
            {isHvideoOnline && (
              <Button
                size="xsmall"
                mode={confirmShutdown ? "filled" : "stroke"}
                variant="error"
                leftIcon={<StopIcon className="size-3.5" />}
                isLoading={shuttingDownHvideo}
                onClick={() => {
                  if (confirmShutdown) {
                    void handleShutdownHvideo();
                  } else {
                    setConfirmShutdown(true);
                  }
                }}
              >
                {confirmShutdown ? "Xác nhận tắt Hvideo?" : "Tắt Hvideo"}
              </Button>
            )}
            <Button
              size="xsmall"
              mode="stroke"
              variant="neutral"
              leftIcon={<RefreshIcon className="size-3.5" />}
              onClick={() => {
                void onCheckHvideo();
                void refreshHvideoJobs();
              }}
            >
              Kiểm tra Hvideo
            </Button>
            <Button
              size="xsmall"
              mode="filled"
              variant="primary"
              leftIcon={<SyncIcon className="size-3.5" />}
              isLoading={syncingPipeline}
              onClick={() => {
                void onSyncPipeline();
                void refreshHvideoJobs();
              }}
            >
              Đồng bộ Hvideo & Outbox ngay
            </Button>
          </div>
        </div>

        {/* Compact Live Hvideo Progress Monitor & Controls */}
        {isHvideoOnline && hvideoJobs && hvideoJobs.jobs.length > 0 && (
          <div className="flex flex-col gap-2 border-t border-stroke-soft-200 pt-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-field-label font-semibold text-text-strong-950">
                  Tiến trình Hvideo ({hvideoTotalCount})
                </span>
                {hvideoActiveCount > 0 && (
                  <Badge size="small" color="primary">
                    {hvideoActiveCount} đang xử lý
                  </Badge>
                )}
                {hvideoPausedCount > 0 && (
                  <Badge size="small" color="warning">
                    {hvideoPausedCount} tạm dừng
                  </Badge>
                )}
              </div>
              <div className="flex items-center gap-1.5">
                {hvideoJobs.jobs.length > visibleHvideoJobs.length || showAllJobs ? (
                  <Button
                    size="2xsmall"
                    mode="ghost"
                    variant="neutral"
                    onClick={() => setShowAllJobs((v) => !v)}
                  >
                    {showAllJobs ? "Chỉ xem đang chạy & gần nhất" : `Xem hết (${hvideoJobs.jobs.length})`}
                  </Button>
                ) : null}
                <Button
                  size="2xsmall"
                  mode="stroke"
                  variant="neutral"
                  onClick={() => setJobsCollapsed((v) => !v)}
                >
                  {jobsCollapsed ? "Mở rộng" : "Thu gọn"}
                </Button>
              </div>
            </div>

            {!jobsCollapsed && (
              <div className="flex max-h-[172px] flex-col gap-1.5 overflow-y-auto pr-1">
                {visibleHvideoJobs.map((job) => {
                  const pct = Math.max(0, Math.min(100, job.progress_percent || 0));
                  const busy = !!jobBusyMap[job.id];
                  const isDeletingConfirm = confirmDeleteJobId === job.id;
                  const etaLabel = job.is_active ? formatShortDuration(job.eta_sec) : "";
                  const elapsedLabel = formatShortDuration(job.elapsed_sec);
                  const showProgressBar =
                    job.is_active ||
                    job.status === "paused" ||
                    job.status === "failed" ||
                    job.status === "error" ||
                    job.status === "qa_needs_review";
                  const stageText =
                    job.is_active && job.current_stage > 0
                      ? `Trạm ${job.current_stage}/8 · ${hvideoStageLabel(job.status, job.current_stage)}`
                      : hvideoStageLabel(job.status, job.current_stage);

                  return (
                    <div
                      key={job.id}
                      className="flex flex-col gap-1 rounded-control border border-stroke-soft-200 bg-bg-weak-50 px-2.5 py-1.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex min-w-0 flex-1 items-center gap-1.5">
                          <span className="shrink-0 font-mono text-secondary text-text-sub-600">
                            #{job.id}
                          </span>
                          <span className="min-w-0 truncate text-ui font-medium text-text-strong-950">
                            {job.title || `Project #${job.id}`}
                          </span>
                          <Badge size="small" color={hvideoJobBadgeColor(job.status, job.is_active)}>
                            {stageText}
                            {job.is_active ? ` · ${pct}%` : ""}
                            {etaLabel ? ` · ~${etaLabel}` : ""}
                          </Badge>
                        </div>
                        <div className="flex shrink-0 items-center gap-1">
                          {job.is_active && (
                            <Button
                              size="2xsmall"
                              mode="stroke"
                              variant="neutral"
                              leftIcon={<PauseIcon className="size-3" />}
                              isLoading={busy}
                              onClick={() => void handleControlHvideoJob(job.id, "pause")}
                            >
                              Tạm dừng
                            </Button>
                          )}
                          {(job.status === "paused" ||
                            job.status === "failed" ||
                            job.status === "error" ||
                            job.status === "queued") && (
                            <Button
                              size="2xsmall"
                              mode="stroke"
                              variant="primary"
                              leftIcon={<PlayIcon className="size-3" />}
                              isLoading={busy}
                              onClick={() => void handleControlHvideoJob(job.id, "resume")}
                            >
                              Tiếp tục
                            </Button>
                          )}
                          <Button
                            size="2xsmall"
                            mode={isDeletingConfirm ? "filled" : "ghost"}
                            variant="error"
                            leftIcon={<DeleteIcon className="size-3" />}
                            isLoading={busy}
                            onClick={() => {
                              if (isDeletingConfirm) {
                                void handleControlHvideoJob(job.id, "delete");
                              } else {
                                setConfirmDeleteJobId(job.id);
                              }
                            }}
                          >
                            {isDeletingConfirm ? "Xác nhận?" : job.is_active ? "Hủy" : "Xóa"}
                          </Button>
                        </div>
                      </div>

                      {showProgressBar && (
                        <div className="flex items-center gap-2">
                          <div className="h-1 w-24 shrink-0 overflow-hidden rounded-full bg-bg-soft-200 sm:w-32">
                            <div
                              className={cn(
                                "h-full rounded-full transition-all",
                                job.status === "failed" || job.status === "error"
                                  ? "bg-error-base"
                                  : job.status === "paused"
                                    ? "bg-warning-base"
                                    : "bg-primary-base",
                              )}
                              style={{ width: `${Math.max(3, pct)}%` }}
                            />
                          </div>
                          <span
                            className={cn(
                              "min-w-0 flex-1 truncate text-secondary",
                              job.status === "failed" || job.status === "error"
                                ? "text-error-text"
                                : "text-text-sub-600",
                            )}
                          >
                            {job.status === "failed" || job.status === "error"
                              ? job.error_message || job.status_message || "Lỗi xử lý video"
                              : job.status_message || stageText}
                            {elapsedLabel && job.is_active ? ` (${elapsedLabel})` : ""}
                          </span>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}

        <div className="grid grid-cols-1 gap-3 border-t border-stroke-soft-200 pt-3 lg:grid-cols-12">
          <div className="flex flex-col gap-1 lg:col-span-3">
            <Input
              label="Địa chỉ Hvideo Server API"
              inputSize="small"
              technical
              value={currentSettings.hvideo_url}
              onChange={(e) => setSettingsDraft((s) => ({ ...s, hvideo_url: e.target.value }))}
              placeholder="http://127.0.0.1:8788"
            />
          </div>
          <div className="flex flex-col gap-1 lg:col-span-4">
            <Input
              label="Đường dẫn Hvideo.exe (tự bật ngầm khi tắt)"
              inputSize="small"
              technical
              value={currentSettings.hvideo_exe_path}
              onChange={(e) => setSettingsDraft((s) => ({ ...s, hvideo_exe_path: e.target.value }))}
              placeholder="D:\Hvideo-Portable\Hvideo.exe"
            />
          </div>
          <div className="flex flex-col gap-1.5 lg:col-span-5">
            <span className="text-field-label font-medium text-text-strong-950">
              Chế độ Tự động hóa khép kín 100%
            </span>
            <div className="flex flex-wrap items-center gap-3">
              <Checkbox
                label="Bật Auto-Pipeline (Tự quét ➔ Tự Render ➔ Tự Lên lịch)"
                checked={currentSettings.auto_pipeline_enabled}
                onCheckedChange={(chk) =>
                  void persistSettings({ ...currentSettings, auto_pipeline_enabled: chk })
                }
              />
            </div>
            <div className="flex flex-wrap items-center gap-2 pt-0.5">
              <SegmentControl
                fit
                size="xsmall"
                value={currentSettings.auto_publish_mode || "publish"}
                onChange={(val) =>
                  void persistSettings({ ...currentSettings, auto_publish_mode: val as PublishMode })
                }
                items={[
                  { label: "Hẹn Lịch Giờ Vàng", value: "publish" },
                  { label: "Lưu Nháp Studio", value: "draft" },
                  { label: "Dry-run Preview", value: "preview" },
                ]}
              />
              <Button
                size="xsmall"
                mode="stroke"
                variant="neutral"
                leftIcon={<SaveIcon className="size-3.5" />}
                onClick={() => void persistSettings(currentSettings)}
              >
                Lưu cấu hình
              </Button>
            </div>
          </div>
        </div>
      </Card>

      {/* Main Split: Niche Campaigns (Left) + Viral Candidates & Console (Right) */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {/* Left Column: Niche Campaigns */}
        <Card variant="surface" padding="sm" className="flex flex-col gap-3 xl:col-span-5">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stroke-soft-200 px-2 pb-2">
            <span className="text-section-label font-semibold text-text-strong-950">
              Chiến dịch Săn Niche ({scoutState.campaigns.length})
            </span>
            <div className="flex flex-wrap items-center gap-1.5">
              {hasIdleEnabled && (
                <Button
                  size="xsmall"
                  mode="stroke"
                  variant="primary"
                  leftIcon={<PlayIcon className="size-3.5" />}
                  onClick={handleRunAllEnabled}
                >
                  Quét tất cả
                </Button>
              )}
              {anyRunning && (
                <Button
                  size="xsmall"
                  mode="stroke"
                  variant="error"
                  leftIcon={<StopIcon className="size-3.5" />}
                  onClick={() => void onCancelScout()}
                >
                  Dừng tất cả ({runningIds.length})
                </Button>
              )}
              <Button
                size="xsmall"
                mode="filled"
                variant="primary"
                leftIcon={<AddIcon className="size-3.5" />}
                onClick={() => openEditor()}
              >
                Tạo chiến dịch
              </Button>
            </div>
          </div>

          {editingCamp && (
            <div className="flex flex-col gap-2.5 rounded-control border border-stroke-soft-200 bg-bg-weak-50 p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-ui font-semibold text-text-strong-950">
                  {editingCamp.id ? `Sửa: ${editingCamp.name}` : "Chiến dịch Niche mới"}
                </span>
                <Button
                  size="2xsmall"
                  mode="ghost"
                  variant="neutral"
                  onClick={() => setEditingCamp(null)}
                >
                  Đóng
                </Button>
              </div>

              <Input
                label="Tên chiến dịch"
                inputSize="small"
                value={editingCamp.name}
                onChange={(e) => setEditingCamp({ ...editingCamp, name: e.target.value })}
                placeholder="VD: GTA 6 Leaks / Drama Ngôn Tình"
              />

              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <div className="flex flex-col gap-1">
                  <span className="text-field-label font-medium text-text-strong-950">
                    Gắn Preset Niche (đồng bộ kênh đăng)
                  </span>
                  <Select
                    size="small"
                    options={nicheOptions}
                    value={editingCamp.niche_preset_id}
                    onChange={(val) => {
                      const preset = config.niche_presets.find((p) => p.id === val);
                      setEditingCamp({
                        ...editingCamp,
                        niche_preset_id: val || "",
                        profile_id: editingCamp.profile_id || preset?.default_profile_id || "",
                      });
                    }}
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <span className="text-field-label font-medium text-text-strong-950">
                    Profile HBrowser đi quét (CDP)
                  </span>
                  <Select
                    size="small"
                    isSearchable
                    options={profileOptions}
                    value={editingCamp.profile_id}
                    onChange={(val) => setEditingCamp({ ...editingCamp, profile_id: val || "" })}
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <div className="flex flex-col gap-1">
                  <span className="text-field-label font-medium text-text-strong-950">
                    Ngôn ngữ đầu ra / Thị trường (Hvideo &amp; AI)
                  </span>
                  <Select
                    size="small"
                    options={[
                      { label: "Tiếng Việt (VN)", value: "vi" },
                      { label: "Tiếng Anh — Mỹ (US / Global)", value: "en" },
                    ]}
                    value={editingCamp.target_lang || "vi"}
                    onChange={(val) => setEditingCamp({ ...editingCamp, target_lang: val || "vi" })}
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <span className="text-field-label font-medium text-text-strong-950">
                    Giọng đọc Hvideo
                  </span>
                  <Select
                    size="small"
                    options={[
                      { label: "Mặc định (VN: VieNeu / US: Edge)", value: "" },
                      { label: "VieNeu-TTS (Tiếng Việt)", value: "vieneu" },
                      { label: "VoxCPM2 48kHz (Clone cảm xúc)", value: "voxcpm2" },
                      { label: "Edge-TTS", value: "edge-tts" },
                    ]}
                    value={editingCamp.tts_engine ?? ""}
                    onChange={(val) => setEditingCamp({ ...editingCamp, tts_engine: val || "" })}
                  />
                </div>
              </div>

              <div className="flex flex-col gap-1.5">
                <span className="text-field-label font-medium text-text-strong-950">
                  Nền tảng nguồn cần săn video
                </span>
                <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
                  {ALL_SCOUT_PLATFORMS.map((pl) => {
                    const checked = editingCamp.platforms.includes(pl.id);
                    return (
                      <Checkbox
                        key={pl.id}
                        hitArea={false}
                        label={pl.short}
                        checked={checked}
                        onCheckedChange={(chk) => {
                          const next = chk
                            ? Array.from(new Set([...editingCamp.platforms, pl.id]))
                            : editingCamp.platforms.filter((p) => p !== pl.id);
                          setEditingCamp({
                            ...editingCamp,
                            platforms: (next.length ? next : ["youtube"]) as ScoutPlatformId[],
                          });
                        }}
                      />
                    );
                  })}
                </div>
              </div>

              <div className="flex flex-col gap-2 rounded-control border border-stroke-soft-200 bg-bg-white-0 p-2.5">
                <Checkbox
                  label="AI tự nghiên cứu & mở rộng từ khóa, kênh đối thủ từ Lịch sử đăng + Niche + Trend"
                  checked={editingCamp.auto_ai_keywords}
                  onCheckedChange={(chk) => setEditingCamp({ ...editingCamp, auto_ai_keywords: chk })}
                />
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-secondary text-text-sub-600">
                    Có thể để trống từ khóa/kênh bên dưới để AI tự tìm theo Preset Niche & Profile.
                  </span>
                  <Button
                    size="xsmall"
                    mode="stroke"
                    variant="primary"
                    leftIcon={<NavPatchLogIcon className="size-3.5" />}
                    isLoading={suggesting}
                    onClick={() => void handleSuggestStrategy()}
                  >
                    AI Tự tìm Từ khóa & Kênh Đối Thủ
                  </Button>
                </div>
                {(strategyPreview || editingCamp.last_ai_summary) && (
                  <div className="flex flex-col gap-1 border-t border-stroke-soft-200 pt-2 text-secondary text-text-strong-950">
                    <div>{strategyPreview?.summary || editingCamp.last_ai_summary}</div>
                    {(strategyPreview?.trending_angles || editingCamp.trending_angles || []).length > 0 && (
                      <div className="text-text-sub-600">
                        Góc khai thác gợi ý:{" "}
                        {(strategyPreview?.trending_angles || editingCamp.trending_angles || []).join(" · ")}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <Textarea
                label="Từ khóa tìm kiếm (mỗi dòng 1 từ khóa — có thể để trống nếu bật AI tự tìm)"
                rows={2}
                value={keywordsText}
                onChange={(e) => setKeywordsText(e.target.value)}
                placeholder={"gta 6 secrets\nshorts drama"}
              />

              <Textarea
                label="Link kênh / Page đối thủ cần theo dõi (mỗi dòng 1 URL)"
                rows={2}
                value={channelsText}
                onChange={(e) => setChannelsText(e.target.value)}
                placeholder={"https://www.youtube.com/@ChannelName\nhttps://www.tiktok.com/@username"}
              />

              <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
                <Input
                  label="Điểm Viral >="
                  inputSize="xsmall"
                  type="number"
                  value={String(editingCamp.min_viral_score)}
                  onChange={(e) =>
                    setEditingCamp({ ...editingCamp, min_viral_score: Number(e.target.value) || 0 })
                  }
                />
                <Input
                  label="Số video/kênh"
                  inputSize="xsmall"
                  type="number"
                  value={String(editingCamp.per_source_limit ?? 12)}
                  onChange={(e) =>
                    setEditingCamp({
                      ...editingCamp,
                      per_source_limit: Math.max(1, Math.min(100, Number(e.target.value) || 12)),
                    })
                  }
                />
                <Input
                  label="Tối đa đẩy/lần"
                  inputSize="xsmall"
                  type="number"
                  value={String(editingCamp.max_per_run)}
                  onChange={(e) =>
                    setEditingCamp({ ...editingCamp, max_per_run: Number(e.target.value) || 1 })
                  }
                />
                <Input
                  label="Chu kỳ (phút)"
                  inputSize="xsmall"
                  type="number"
                  value={String(editingCamp.interval_minutes)}
                  onChange={(e) =>
                    setEditingCamp({ ...editingCamp, interval_minutes: Number(e.target.value) || 60 })
                  }
                />
                <Input
                  label="Thời lượng tối đa (s)"
                  inputSize="xsmall"
                  type="number"
                  value={String(editingCamp.max_duration_sec ?? 600)}
                  onChange={(e) =>
                    setEditingCamp({
                      ...editingCamp,
                      max_duration_sec: Math.max(30, Number(e.target.value) || 600),
                    })
                  }
                />
              </div>

              <div className="flex flex-col gap-1.5">
                <span className="text-field-label font-medium text-text-strong-950">
                  Kênh đích khi HBrowser tự đăng
                </span>
                <div className="flex flex-wrap gap-2">
                  {ALL_PLATFORMS.map((pl) => (
                    <Checkbox
                      key={pl.id}
                      hitArea={false}
                      label={pl.short}
                      checked={editingCamp.target_publish_platforms.includes(pl.id)}
                      onCheckedChange={(chk) => {
                        const next = chk
                          ? Array.from(new Set([...editingCamp.target_publish_platforms, pl.id]))
                          : editingCamp.target_publish_platforms.filter((p) => p !== pl.id);
                        setEditingCamp({ ...editingCamp, target_publish_platforms: next });
                      }}
                    />
                  ))}
                </div>
              </div>

              <div className="flex flex-col gap-1 border-t border-stroke-soft-200 pt-2">
                <Checkbox
                  label="Tự cắt Highlight 35–58s (bỏ tick với Phim AI để giữ trọn tập)"
                  checked={editingCamp.highlight_mode ?? true}
                  onCheckedChange={(chk) => setEditingCamp({ ...editingCamp, highlight_mode: chk })}
                />
                <Checkbox
                  label="Tự động đẩy video đạt ngưỡng sang Hvideo AutoPilot"
                  checked={editingCamp.auto_push_hvideo}
                  onCheckedChange={(chk) => setEditingCamp({ ...editingCamp, auto_push_hvideo: chk })}
                />
                <Checkbox
                  label="Tự động xếp lịch giờ vàng khi Hvideo xuất Outbox"
                  checked={editingCamp.auto_schedule_publish}
                  onCheckedChange={(chk) =>
                    setEditingCamp({ ...editingCamp, auto_schedule_publish: chk })
                  }
                />
                <Checkbox
                  label="Tránh đăng trùng lên cùng nền tảng nguồn (VD: nguồn YouTube sẽ bỏ YouTube)"
                  checked={editingCamp.avoid_same_platform_repost ?? true}
                  onCheckedChange={(chk) =>
                    setEditingCamp({ ...editingCamp, avoid_same_platform_repost: chk })
                  }
                />
                <Checkbox
                  label="Bật chiến dịch này trong Auto-Pipeline"
                  checked={editingCamp.enabled}
                  onCheckedChange={(chk) => setEditingCamp({ ...editingCamp, enabled: chk })}
                />
              </div>

              <div className="flex justify-end gap-2 pt-1">
                <Button size="xsmall" mode="stroke" variant="neutral" onClick={() => setEditingCamp(null)}>
                  Hủy
                </Button>
                <Button
                  size="xsmall"
                  mode="filled"
                  variant="primary"
                  leftIcon={<SaveIcon className="size-3.5" />}
                  onClick={() => void handleSaveCampaign()}
                >
                  Lưu chiến dịch
                </Button>
              </div>
            </div>
          )}

          {scoutState.campaigns.length === 0 ? (
            <div className="p-5 text-center text-ui text-text-sub-600">
              Chưa có chiến dịch Niche nào. Bấm <strong>Tạo chiến dịch</strong> để AI tự quét trend từ
              TikTok, Douyin, YouTube, FB Reels, Bilibili và Tiểu Hồng Thư.
            </div>
          ) : (
            <div className="flex max-h-[600px] flex-col gap-2 overflow-y-auto pr-1">
              {scoutState.campaigns.map((camp) => {
                const effProfileId = resolveCampaignProfileId(camp);
                const runInfo = runningCampaigns[camp.id];
                const isThisRunning = Boolean(runInfo);
                const isPushLoading = Boolean(runInfo && !runInfo.dryRun);
                const isDryRunLoading = Boolean(runInfo && runInfo.dryRun);
                const isBrowserVisible = Boolean(effProfileId && browserVisibleMap[effProfileId]);

                const elapsedSec = runInfo
                  ? Math.max(0, Math.floor((nowMs - runInfo.startedAtMs) / 1000))
                  : 0;
                const displayPercent = runInfo
                  ? Math.min(98, Math.max(runInfo.percent, Math.round((elapsedSec / Math.max(10, runInfo.estimatedTotalSec)) * 88)))
                  : 0;
                let etaSec = 0;
                if (runInfo) {
                  if (displayPercent >= 25 && elapsedSec >= 4) {
                    etaSec = Math.max(0, Math.round((elapsedSec * (100 - displayPercent)) / displayPercent));
                  } else {
                    etaSec = Math.max(0, Math.round(runInfo.estimatedTotalSec - elapsedSec));
                  }
                }
                const etaLabel = runInfo
                  ? etaSec > 2
                    ? ` · Còn ~${etaSec}s`
                    : " · Sắp xong..."
                  : "";

                return (
                  <div
                    key={camp.id}
                    className="flex flex-col gap-2 rounded-control border border-stroke-soft-200 bg-bg-white-0 p-2.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex min-w-0 flex-1 items-center gap-1.5">
                        <span className="truncate text-ui font-semibold text-text-strong-950">
                          {camp.name}
                        </span>
                        <Badge size="small" color={camp.target_lang === "en" ? "warning" : "gray"}>
                          {camp.target_lang === "en" ? "US" : "VN"}
                        </Badge>
                        {camp.avoid_same_platform_repost !== false && (
                          <Badge size="small" color="information">
                            Tránh trùng nguồn
                          </Badge>
                        )}
                        <span className="truncate text-secondary text-text-sub-600">
                          {camp.platforms.join(", ")} · {formatRelTime(camp.last_run_ms)}
                        </span>
                      </div>
                      <div className="shrink-0">
                        <Checkbox
                          hitArea={false}
                          label="Tự chạy"
                          checked={camp.enabled}
                          onCheckedChange={(chk) => void handleToggleCampaignEnabled(camp, chk)}
                        />
                      </div>
                    </div>

                    {runInfo && (
                      <div className="flex flex-col gap-1.5 rounded-control border border-stroke-soft-200 bg-bg-weak-50 px-2.5 py-2">
                        <div className="flex items-center justify-between gap-2 text-secondary">
                          <div className="flex min-w-0 items-center gap-1.5">
                            <Badge
                              size="small"
                              color={runInfo.stepBadge === "Chờ CAPTCHA" ? "warning" : "primary"}
                            >
                              {runInfo.stepBadge}
                            </Badge>
                            <span className="truncate text-text-strong-950">{runInfo.stepText}</span>
                          </div>
                          <span className="shrink-0 font-mono text-text-sub-600">
                            {displayPercent}% · {elapsedSec}s{etaLabel}
                          </span>
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-stroke-soft-200">
                          <div
                            className="h-full rounded-full bg-primary-base transition-all duration-300"
                            style={{ width: `${Math.min(99, Math.max(5, displayPercent))}%` }}
                          />
                        </div>
                      </div>
                    )}

                    <div className="flex flex-wrap items-center gap-1.5">
                      <Button
                        size="2xsmall"
                        mode="filled"
                        variant="primary"
                        leftIcon={<PlayIcon className="size-3.5" />}
                        isLoading={isPushLoading}
                        disabled={isDryRunLoading}
                        onClick={() => launchCampaignRun(camp, false)}
                      >
                        Quét &amp; Đẩy Hvideo
                      </Button>
                      {isThisRunning && (
                        <Button
                          size="2xsmall"
                          mode="stroke"
                          variant="error"
                          leftIcon={<StopIcon className="size-3.5" />}
                          onClick={() => void onCancelScout(camp.id)}
                        >
                          Dừng quét
                        </Button>
                      )}
                      <Button
                        size="2xsmall"
                        mode="stroke"
                        variant="neutral"
                        isLoading={isDryRunLoading}
                        disabled={isPushLoading}
                        onClick={() => launchCampaignRun(camp, true)}
                      >
                        Chỉ quét thử
                      </Button>
                      {effProfileId && (
                        <Button
                          size="2xsmall"
                          mode="stroke"
                          variant="neutral"
                          leftIcon={
                            isBrowserVisible ? (
                              <EyeOffIcon className="size-3.5" />
                            ) : (
                              <EyeIcon className="size-3.5" />
                            )
                          }
                          isLoading={togglingProfileId === effProfileId}
                          onClick={() =>
                            void handleToggleBrowserVisibility(effProfileId, !isBrowserVisible)
                          }
                        >
                          {isBrowserVisible ? "Ẩn trình duyệt" : "Hiện trình duyệt"}
                        </Button>
                      )}
                      <Button
                        size="2xsmall"
                        mode="stroke"
                        variant="neutral"
                        leftIcon={<EditIcon className="size-3.5" />}
                        onClick={() => openEditor(camp)}
                      >
                        Sửa
                      </Button>
                      <Button
                        size="2xsmall"
                        mode="ghost"
                        variant="error"
                        leftIcon={<DeleteIcon className="size-3.5" />}
                        onClick={() => void handleDeleteCampaign(camp)}
                      >
                        Xóa
                      </Button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </Card>

        {/* Right Column: Viral Candidates & Live Scout Console */}
        <Card variant="surface" padding="md" className="flex flex-col gap-3 xl:col-span-7">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stroke-soft-200 pb-2">
            <span className="text-section-label font-semibold text-text-strong-950">
              Bảng Xếp Hạng Viral & Phân Tích AI ({filteredCandidates.length})
            </span>
            <div className="flex flex-wrap items-center gap-2">
              {anyRunning && (
                <Button
                  size="xsmall"
                  mode="stroke"
                  variant="error"
                  leftIcon={<StopIcon className="size-3.5" />}
                  onClick={() => void onCancelScout()}
                >
                  Dừng tất cả ({runningIds.length})
                </Button>
              )}
              {checkedList.length > 0 && (
                pushableChecked.length > 0 ? (
                  <Button
                    size="xsmall"
                    mode="filled"
                    variant="primary"
                    isLoading={bulkPushing}
                    onClick={() => void handlePushCandidates(pushableChecked, true)}
                  >
                    Đẩy {pushableChecked.length} video sang Hvideo
                    {pushableChecked.length < checkedList.length
                      ? ` (bỏ qua ${checkedList.length - pushableChecked.length} trùng)`
                      : ""}
                  </Button>
                ) : (
                  <Button size="xsmall" mode="stroke" variant="neutral" disabled>
                    Đã đẩy ({checkedList.length})
                  </Button>
                )
              )}
              {filteredCandidates.length > 0 && (
                <Button
                  size="xsmall"
                  mode="ghost"
                  variant="neutral"
                  onClick={() => void handleClearCandidates()}
                >
                  Dọn danh sách
                </Button>
              )}
            </div>
          </div>

          {/* Filter Strip */}
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-4">
            <Select
              size="xsmall"
              options={[
                { label: "Tất cả chiến dịch", value: "" },
                ...scoutState.campaigns.map((c) => ({ label: c.name, value: c.id })),
              ]}
              value={filterCampId}
              onChange={(v) => setFilterCampId(v || "")}
            />
            <Select
              size="xsmall"
              options={[
                { label: "Tất cả nền tảng", value: "" },
                ...ALL_SCOUT_PLATFORMS.map((p) => ({ label: p.label, value: p.id })),
              ]}
              value={filterPlat}
              onChange={(v) => setFilterPlat(v || "")}
            />
            <Select
              size="xsmall"
              options={[
                { label: "Mọi trạng thái", value: "" },
                { label: "Mới quét", value: "discovered" },
                { label: "Đã gửi Hvideo", value: "queued_hvideo" },
                { label: "Đang Render", value: "rendering" },
                { label: "Tạm dừng", value: "paused" },
                { label: "Sẵn Outbox", value: "ready_outbox" },
                { label: "Đã lên lịch", value: "scheduled" },
                { label: "Đã đăng", value: "published" },
                { label: "Lỗi xử lý", value: "failed" },
              ]}
              value={filterStatus}
              onChange={(v) => setFilterStatus(v || "")}
            />
            <Select
              size="xsmall"
              options={[
                { label: "Xếp: Viral cao nhất", value: "viral" },
                { label: "Xếp: Mới nhất trước", value: "newest" },
                { label: "Xếp: Tập cũ → mới", value: "oldest" },
              ]}
              value={sortBy}
              onChange={(v) => setSortBy((v as "viral" | "newest" | "oldest") || "viral")}
            />
          </div>

          {filteredCandidates.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-control border border-stroke-soft-200 bg-bg-weak-50 px-2.5 py-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-secondary text-text-sub-600">Chọn nhanh:</span>
                <div className="w-16">
                  <Input
                    inputSize="xsmall"
                    type="number"
                    value={String(quickPickCount)}
                    onChange={(e) =>
                      setQuickPickCount(Math.max(1, Math.min(100, Number(e.target.value) || 18)))
                    }
                  />
                </div>
                <Button
                  size="2xsmall"
                  mode="stroke"
                  variant="primary"
                  onClick={handleQuickSelectTopN}
                >
                  Chọn {Math.max(1, Math.min(100, quickPickCount))} chưa đẩy
                </Button>
                {checkedList.length > 0 && (
                  <Button
                    size="2xsmall"
                    mode="ghost"
                    variant="neutral"
                    onClick={() => setSelectedIds({})}
                  >
                    Bỏ chọn ({checkedList.length})
                  </Button>
                )}
              </div>
              {pushableChecked.length > 1 && (
                <Checkbox
                  hitArea={false}
                  label="Đẩy tập cũ → mới"
                  checked={pushOldestFirst}
                  onCheckedChange={(chk) => setPushOldestFirst(chk)}
                />
              )}
            </div>
          )}

          {filteredCandidates.length === 0 ? (
            <div className="rounded-control border border-stroke-soft-200 bg-bg-weak-50 p-6 text-center text-ui text-text-sub-600">
              Chưa có video nào khớp bộ lọc. Hãy tạo chiến dịch bên trái rồi bấm{" "}
              <strong>Quét & Đẩy Hvideo</strong>.
            </div>
          ) : (
            <div className="flex max-h-[440px] flex-col gap-2 overflow-y-auto pr-1">
              {filteredCandidates.map((cand) => {
                const liveJob = cand.hvideo_project_id
                  ? hvideoJobsById.get(cand.hvideo_project_id)
                  : undefined;
                const stMeta =
                  liveJob && liveJob.is_active && cand.status !== "scheduled" && cand.status !== "published"
                    ? {
                        label: `Trạm ${Math.max(1, liveJob.current_stage)}/8 · ${liveJob.progress_percent}% (#${liveJob.id})`,
                        color: "primary" as BadgeColor,
                      }
                    : liveJob?.status === "paused" &&
                        cand.status !== "scheduled" &&
                        cand.status !== "published"
                      ? {
                          label: `Tạm dừng Trạm ${Math.max(1, liveJob.current_stage)}/8 (#${liveJob.id})`,
                          color: "warning" as BadgeColor,
                        }
                      : candidateStatusMeta(cand);
                const alreadyPushed = isCandidateAlreadyPushed(cand);
                const vMeta = verdictLabel(cand.ai_verdict);
                const campLabel = scoutState.campaigns.find((c) => c.id === cand.campaign_id)?.name;
                return (
                  <div
                    key={cand.id}
                    className={cn(
                      "flex flex-col gap-2 rounded-control border border-stroke-soft-200 bg-bg-white-0 p-3",
                    )}
                  >
                    <div className="flex items-start gap-2.5">
                      <div className="pt-0.5">
                        <Checkbox
                          hitArea={false}
                          checked={!!selectedIds[cand.id]}
                          onCheckedChange={(chk) =>
                            setSelectedIds((prev) => ({ ...prev, [cand.id]: chk }))
                          }
                        />
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {campLabel && (
                            <Badge size="small" color="gray">
                              {campLabel}
                            </Badge>
                          )}
                          <Badge size="small" color="information">
                            {cand.platform.toUpperCase()}
                          </Badge>
                          <Badge size="small" color={scoreColor(cand.viral_score)}>
                            Viral {cand.viral_score}/100
                          </Badge>
                          <Badge size="small" color={vMeta.color}>
                            {vMeta.label}
                          </Badge>
                          <Badge size="small" color={stMeta.color}>
                            {stMeta.label}
                          </Badge>
                          {cand.has_heatmap && (
                            <Badge size="small" color="primary">
                              Most Replayed
                            </Badge>
                          )}
                        </div>

                        <div className="mt-1 text-ui font-semibold text-text-strong-950">
                          {cand.ai_title_vi || cand.title || cand.url}
                        </div>
                        {cand.ai_title_vi && cand.title && cand.ai_title_vi !== cand.title && (
                          <div className="truncate text-secondary text-text-sub-600">
                            Gốc: {cand.title}
                          </div>
                        )}
                        {cand.ai_hook_vi && (
                          <div className="mt-0.5 text-secondary text-primary-text">
                            Hook 3s: "{cand.ai_hook_vi}"
                          </div>
                        )}
                        {cand.ai_reason && (
                          <div className="mt-0.5 text-secondary text-text-sub-600">{cand.ai_reason}</div>
                        )}

                        <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2">
                          <div className="text-secondary text-text-sub-600">
                            {cand.author ? `@${cand.author} · ` : ""}
                            {cand.published_at > 0 ? `${formatShortDate(cand.published_at)} · ` : ""}
                            {formatCompactNum(cand.views_per_hour)} view/h · {formatCompactNum(cand.views)} view ·{" "}
                            {formatCompactNum(cand.likes)} tim · {Math.round(cand.duration_sec)}s
                          </div>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Button
                              size="2xsmall"
                              mode="stroke"
                              variant="neutral"
                              leftIcon={<ExternalLinkIcon className="size-3.5" />}
                              onClick={() => void openUrl(cand.url).catch(() => {})}
                            >
                              Mở gốc
                            </Button>
                            {alreadyPushed ? (
                              <Button
                                size="2xsmall"
                                mode="stroke"
                                variant="neutral"
                                disabled
                              >
                                {liveJob?.is_active
                                  ? `Đang xử lý #${cand.hvideo_project_id}`
                                  : cand.hvideo_project_id
                                    ? `Đã đẩy #${cand.hvideo_project_id}`
                                    : "Đã đẩy Hvideo"}
                              </Button>
                            ) : (
                              <Button
                                size="2xsmall"
                                mode={cand.status === "failed" ? "stroke" : "filled"}
                                variant="primary"
                                isLoading={!!pushingMap[cand.id]}
                                onClick={() => void handlePushCandidates([cand], false)}
                              >
                                {cand.status === "failed" ? "Thử đẩy lại" : "Đẩy sang Hvideo"}
                              </Button>
                            )}
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* Live Scout Console */}
          <div className="flex flex-col gap-1 border-t border-stroke-soft-200 pt-2">
            <span className="text-field-label font-medium text-text-strong-950">
              Nhật ký AI Niche Scout & Auto-Pipeline
            </span>
            <div className="h-[160px] overflow-y-auto rounded-control border border-stroke-soft-200 bg-bg-weak-50 p-2 font-mono text-secondary text-text-strong-950">
              {scoutLogs.length === 0 ? (
                <span className="text-text-sub-600">
                  Chưa có hoạt động Scout nào. Tạo chiến dịch hoặc bật Auto-Pipeline 100% để theo dõi
                  dây chuyền tự động tại đây.
                </span>
              ) : (
                scoutLogs.map((l) => (
                  <div key={l.id}>
                    <span className="text-text-sub-600">[{l.ts}]</span>{" "}
                    <span className="font-semibold text-primary-text">[{l.platform}]</span> {l.message}
                  </div>
                ))
              )}
            </div>
          </div>
        </Card>
      </div>
    </div>
  );
}
