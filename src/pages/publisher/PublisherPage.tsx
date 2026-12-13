import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { open } from "@tauri-apps/plugin-dialog";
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
import { toast } from "../../shared/model/toast";
import {
  FolderIcon,
  PlayIcon,
  RefreshIcon,
  SaveIcon,
  StopIcon,
  ExternalLinkIcon,
} from "../../shared/icons";
import {
  ALL_PLATFORMS,
  cancelPublishJob,
  cancelScoutRun,
  checkHvideoStatus,
  getPublisherConfig,
  getScoutState,
  inspectStudio,
  onPublisherEvent,
  onScoutEvent,
  openStudio,
  readScreenshot,
  runPublishJob,
  runScoutCampaign,
  saveManifest,
  savePublisherConfig,
  saveScoutSettings,
  scanOutbox,
  syncScoutPipeline,
  type NichePreset,
  type OutboxProjectItem,
  type PlatformId,
  type PublishMode,
  type PublisherConfig,
  type PublisherEventPayload,
  type ScoutEventPayload,
  type ScoutHvideoHealth,
  type ScoutState,
  type StudioInspectResult,
} from "./api";
import { ScoutPanel, type RunningCampaignInfo, type ScoutLogItem } from "./ScoutPanel";

type LogLine = {
  id: number;
  ts: string;
  folder: string;
  platform: string;
  message: string;
  kind: string;
};

const PRIME_SLOTS: ReadonlyArray<{ label: string; hour: number; minute: number }> = [
  { label: "Sáng 07:30", hour: 7, minute: 30 },
  { label: "Sáng 09:30", hour: 9, minute: 30 },
  { label: "Tối 19:00", hour: 19, minute: 0 },
  { label: "Tối 21:00", hour: 21, minute: 0 },
  { label: "Tối 23:00", hour: 23, minute: 0 },
];

function formatScheduleDt(d: Date): string {
  const yyyy = d.getFullYear();
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `${yyyy}-${mm}-${dd} ${hh}:${mi}`;
}

function roundUpTo5Min(d: Date): Date {
  const ms = d.getTime();
  const step = 5 * 60_000;
  return new Date(Math.ceil(ms / step) * step);
}

function nextPrimeSlot(hour: number, minute: number, minMinutesAhead = 20): Date {
  const now = new Date();
  const threshold = now.getTime() + minMinutesAhead * 60_000;
  const candidate = new Date(now.getFullYear(), now.getMonth(), now.getDate(), hour, minute, 0, 0);
  if (candidate.getTime() < threshold) {
    candidate.setDate(candidate.getDate() + 1);
  }
  return candidate;
}

function computeStaggeredSlots(count: number): string[] {
  if (count <= 0) return [];
  const slotsPerDay = [
    { hour: 19, minute: 0 },
    { hour: 21, minute: 0 },
    { hour: 23, minute: 0 },
    { hour: 7, minute: 30 },
    { hour: 9, minute: 30 },
  ];
  const threshold = Date.now() + 20 * 60_000;
  const now = new Date();
  const candidates: Date[] = [];
  for (let dayOffset = 0; dayOffset < Math.max(10, count); dayOffset++) {
    for (const s of slotsPerDay) {
      const dt = new Date(now.getFullYear(), now.getMonth(), now.getDate() + dayOffset, s.hour, s.minute, 0, 0);
      if (dt.getTime() >= threshold) {
        candidates.push(dt);
      }
    }
  }
  candidates.sort((a, b) => a.getTime() - b.getTime());
  return candidates.slice(0, count).map(formatScheduleDt);
}

const TARGET_PLATFORM_SET = new Set<PlatformId>([
  "tiktok",
  "youtube",
  "facebook",
  "instagram",
  "threads",
  "x",
]);

function hostMatches(host: string, domain: string): boolean {
  return host === domain || host.endsWith(`.${domain}`);
}

function detectSourcePlatform(sourceUrl?: string, candidateId?: string): PlatformId | null {
  const raw = (sourceUrl ?? "").trim();
  if (raw) {
    try {
      const host = new URL(raw).hostname.toLowerCase();
      if (hostMatches(host, "youtube.com") || hostMatches(host, "youtu.be")) return "youtube";
      if (hostMatches(host, "tiktok.com")) return "tiktok";
      if (hostMatches(host, "facebook.com") || hostMatches(host, "fb.watch") || hostMatches(host, "fb.com")) {
        return "facebook";
      }
      if (hostMatches(host, "instagram.com")) return "instagram";
      if (hostMatches(host, "threads.com") || hostMatches(host, "threads.net")) return "threads";
      if (hostMatches(host, "x.com") || hostMatches(host, "twitter.com")) return "x";
    } catch {
      // Ignore malformed URL and fall back to candidateId prefix.
    }
  }
  const prefix = (candidateId ?? "").split(":")[0].trim().toLowerCase() as PlatformId;
  return TARGET_PLATFORM_SET.has(prefix) ? prefix : null;
}

function validateSchedule(
  raw: string,
  publishNow: boolean,
  selected: Record<PlatformId, boolean>,
): { valid: boolean; color: BadgeColor; text: string } {
  if (publishNow) {
    return { valid: true, color: "information", text: "Đăng ngay" };
  }
  const trimmed = raw.trim();
  if (!trimmed) {
    return { valid: false, color: "warning", text: "Chưa nhập giờ hẹn" };
  }
  const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})$/.exec(trimmed);
  if (!m) {
    return { valid: false, color: "error", text: "Sai định dạng (YYYY-MM-DD HH:MM)" };
  }
  const dt = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]), 0, 0);
  if (Number.isNaN(dt.getTime())) {
    return { valid: false, color: "error", text: "Ngày giờ không hợp lệ" };
  }
  const diffMin = (dt.getTime() - Date.now()) / 60_000;
  if (diffMin < 15) {
    return { valid: false, color: "error", text: "Phải cách hiện tại >= 15 phút" };
  }
  const hasMbs = Boolean(selected.facebook || selected.instagram);
  if (hasMbs && diffMin < 20) {
    return { valid: false, color: "error", text: "Meta MBS (FB/IG) cần >= 20 phút" };
  }
  if (selected.tiktok) {
    if (diffMin > 10 * 24 * 60) {
      return { valid: false, color: "warning", text: "Vượt quá 10 ngày (TikTok)" };
    }
    if (dt.getMinutes() % 5 !== 0) {
      return { valid: false, color: "error", text: "Phút phải chia hết cho 5 (TikTok)" };
    }
  } else if (hasMbs) {
    if (diffMin > 29 * 24 * 60) {
      return { valid: false, color: "warning", text: "Vượt quá 29 ngày (Meta MBS)" };
    }
  } else if (selected.threads) {
    if (diffMin > 75 * 24 * 60) {
      return { valid: false, color: "warning", text: "Vượt quá 75 ngày (Threads)" };
    }
  }
  return { valid: true, color: "success", text: "Lịch hợp lệ" };
}

function statusBadgeColor(status?: string): BadgeColor {
  switch (status) {
    case "published":
    case "scheduled":
      return "success";
    case "draft_saved":
    case "preview_ready":
      return "information";
    case "running":
      return "primary";
    case "blocked":
      return "warning";
    case "failed":
    case "cancelled":
      return "error";
    default:
      return "gray";
  }
}

function statusLabel(status?: string): string {
  switch (status) {
    case "published":
      return "Đã đăng";
    case "scheduled":
      return "Đã hẹn giờ";
    case "draft_saved":
      return "Đã lưu nháp";
    case "preview_ready":
      return "Sẵn sàng (Preview)";
    case "running":
      return "Đang chạy...";
    case "blocked":
      return "Cần xác minh";
    case "failed":
      return "Lỗi";
    case "cancelled":
      return "Đã dừng";
    default:
      return "Chờ";
  }
}

const persistedPublisherSession: {
  activeView: "scout" | "outbox";
  runningScoutCampaigns: Record<string, RunningCampaignInfo>;
  captchaAlert: { campaignId?: string; platform?: string; message: string } | null;
  scoutLogs: ScoutLogItem[];
  logs: LogLine[];
  liveStatus: Record<string, string>;
} = {
  activeView: "scout",
  runningScoutCampaigns: {},
  captchaAlert: null,
  scoutLogs: [],
  logs: [],
  liveStatus: {},
};

export function PublisherPage() {
  const profiles = useProfile((s) => s.profiles);
  const runningMap = useProfile((s) => s.running);

  const [config, setConfig] = useState<PublisherConfig>({
    outbox_dir: "D:\\Hvideo-Portable\\workspace\\outbox",
    default_profile_id: null,
    platform_profiles: {},
    niche_presets: [],
    default_mode: "preview",
    page_dir: "",
    youtube_channel_id: "",
    facebook_page_id: "",
    facebook_page_name: "",
    instagram_handle: "",
    threads_handle: "",
    batch_delay_sec: 4,
  });
  const [projects, setProjects] = useState<OutboxProjectItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedFolder, setSelectedFolder] = useState<string | null>(null);
  const [batchFolders, setBatchFolders] = useState<Record<string, boolean>>({});
  const [showPlatformMap, setShowPlatformMap] = useState(false);
  const [newPresetName, setNewPresetName] = useState("");
  const [activePresetId, setActivePresetId] = useState<string>("");

  // Selected project editable manifest state
  const [editTitle, setEditTitle] = useState("");
  const [editCaption, setEditCaption] = useState("");
  const [editHashtags, setEditHashtags] = useState("");
  const [editSchedule, setEditSchedule] = useState("");
  const [editPublishNow, setEditPublishNow] = useState(true);
  const [editHook, setEditHook] = useState("");
  const [editCredit, setEditCredit] = useState("");
  const [editSound, setEditSound] = useState("");
  const [editSoundMatch, setEditSoundMatch] = useState("");
  const [editSoundDb, setEditSoundDb] = useState("-18");
  const [editYtVisibility, setEditYtVisibility] = useState("public");
  const [editYtChannelId, setEditYtChannelId] = useState("");
  const [editFbPageId, setEditFbPageId] = useState("");
  const [editFbPageName, setEditFbPageName] = useState("");
  const [editIgHandle, setEditIgHandle] = useState("");
  const [editThreadsHandle, setEditThreadsHandle] = useState("");

  const [selectedPlatforms, setSelectedPlatforms] = useState<Record<PlatformId, boolean>>({
    tiktok: true,
    youtube: true,
    facebook: true,
    instagram: false,
    threads: false,
    x: false,
  });
  const [runMode, setRunMode] = useState<PublishMode>("preview");

  // Execution & Inspector state
  const [activeView, setActiveView] = useState<"scout" | "outbox">(persistedPublisherSession.activeView);
  const [runningJob, setRunningJob] = useState(false);
  const [inspectingPlatform, setInspectingPlatform] = useState<PlatformId | null>(null);
  const [inspectResults, setInspectResults] = useState<Partial<Record<PlatformId, StudioInspectResult>>>({});
  const [liveStatus, setLiveStatus] = useState<Record<string, string>>(persistedPublisherSession.liveStatus);
  const [logs, setLogs] = useState<LogLine[]>(persistedPublisherSession.logs);
  const [previewImg, setPreviewImg] = useState<{ label: string; dataUrl: string } | null>(null);

  // AI Niche Scout & Closed-Loop Auto-Pipeline state
  const [scoutState, setScoutState] = useState<ScoutState>({
    settings: {
      hvideo_url: "http://127.0.0.1:8788",
      hvideo_exe_path: "D:\\Hvideo-Portable\\Hvideo.exe",
      auto_pipeline_enabled: false,
      auto_publish_mode: "publish",
    },
    campaigns: [],
    candidates: [],
    seen_ids: [],
  });
  const [hvideoHealth, setHvideoHealth] = useState<ScoutHvideoHealth | null>(null);
  const [runningScoutCampaigns, setRunningScoutCampaigns] = useState<
    Record<string, RunningCampaignInfo>
  >(persistedPublisherSession.runningScoutCampaigns);
  const [captchaAlert, setCaptchaAlert] = useState<{
    campaignId?: string;
    platform?: string;
    message: string;
  } | null>(persistedPublisherSession.captchaAlert);
  const [syncingPipeline, setSyncingPipeline] = useState(false);
  const [scoutLogs, setScoutLogs] = useState<ScoutLogItem[]>(persistedPublisherSession.scoutLogs);

  const runningJobRef = useRef(false);
  const runningScoutCampaignsRef = useRef<Record<string, boolean>>(
    Object.fromEntries(Object.keys(persistedPublisherSession.runningScoutCampaigns).map((id) => [id, true])),
  );
  const syncingRef = useRef(false);
  const pauseRequestedRef = useRef(false);
  const scoutStateRef = useRef(scoutState);
  const cancelCooldownUntilRef = useRef(0);

  useEffect(() => {
    persistedPublisherSession.activeView = activeView;
  }, [activeView]);

  useEffect(() => {
    persistedPublisherSession.runningScoutCampaigns = runningScoutCampaigns;
  }, [runningScoutCampaigns]);

  useEffect(() => {
    persistedPublisherSession.captchaAlert = captchaAlert;
  }, [captchaAlert]);

  useEffect(() => {
    persistedPublisherSession.scoutLogs = scoutLogs;
  }, [scoutLogs]);

  useEffect(() => {
    persistedPublisherSession.logs = logs;
  }, [logs]);

  useEffect(() => {
    persistedPublisherSession.liveStatus = liveStatus;
  }, [liveStatus]);

  useEffect(() => {
    runningJobRef.current = runningJob;
  }, [runningJob]);

  useEffect(() => {
    syncingRef.current = syncingPipeline;
  }, [syncingPipeline]);

  useEffect(() => {
    scoutStateRef.current = scoutState;
  }, [scoutState]);

  const refreshAll = useCallback(async () => {
    setLoading(true);
    try {
      const [cfg, items] = await Promise.all([getPublisherConfig(), scanOutbox()]);
      setConfig({
        ...cfg,
        page_dir: cfg.page_dir ?? "",
        youtube_channel_id: cfg.youtube_channel_id ?? "",
        facebook_page_id: cfg.facebook_page_id ?? "",
        facebook_page_name: cfg.facebook_page_name ?? "",
        instagram_handle: cfg.instagram_handle ?? "",
        threads_handle: cfg.threads_handle ?? "",
        batch_delay_sec: cfg.batch_delay_sec ?? 4,
      });
      if (cfg.default_mode === "draft" || cfg.default_mode === "publish" || cfg.default_mode === "preview") {
        setRunMode(cfg.default_mode);
      }
      setProjects(items);
      if (items.length > 0 && !items.some((i) => i.folder_name === selectedFolder)) {
        setSelectedFolder(items[0].folder_name);
      }
    } catch (e) {
      toast.fail({ title: "Không đọc được Hvideo Outbox", detail: e });
    } finally {
      setLoading(false);
    }
  }, [selectedFolder]);

  const handleCheckHvideo = useCallback(async () => {
    try {
      const status = await checkHvideoStatus();
      setHvideoHealth(status);
    } catch {
      setHvideoHealth(null);
    }
  }, []);

  const handleRunScoutCampaign = useCallback(
    async (campaignId: string, dryRun = false) => {
      if (runningScoutCampaignsRef.current[campaignId]) return;
      runningScoutCampaignsRef.current[campaignId] = true;
      const camp = scoutStateRef.current.campaigns.find((c) => c.id === campaignId);
      const srcCount = Math.max(1, (camp?.keywords.length || 0) + (camp?.channel_urls.length || 0));
      const plats = camp?.platforms ?? ["youtube"];
      let maxPlatSec = 6;
      for (const p of plats) {
        const pSec =
          p === "youtube" || p === "bilibili"
            ? 7
            : Math.ceil(Math.min(10, srcCount) / 3) * 5 + 4;
        if (pSec > maxPlatSec) maxPlatSec = pSec;
      }
      const estSec = 8 + (dryRun ? 0 : 6) + maxPlatSec;
      setRunningScoutCampaigns((prev) => ({
        ...prev,
        [campaignId]: {
          dryRun,
          startedAtMs: Date.now(),
          estimatedTotalSec: Math.max(14, Math.min(40, estSec)),
          stepBadge: "Bước 1/4",
          stepText: "Đang khởi tạo & kết nối Profile...",
          percent: 8,
        },
      }));
      try {
        const next = await runScoutCampaign(campaignId, dryRun);
        setScoutState(next);
        await handleCheckHvideo();
        toast.ok(dryRun ? "Hoàn tất quét thử nghiệm Niche" : "Đã hoàn tất quét & đẩy video sang Hvideo");
      } catch (e) {
        const msg = String(e ?? "");
        if (msg.includes("Đã dừng")) {
          toast.info("Đã dừng quét AI Niche Scout");
          void getScoutState().then(setScoutState).catch(() => {});
        } else {
          toast.fail({ title: "Lỗi khi chạy AI Niche Scout", detail: e });
        }
      } finally {
        delete runningScoutCampaignsRef.current[campaignId];
        setRunningScoutCampaigns((prev) => {
          const next = { ...prev };
          delete next[campaignId];
          return next;
        });
        setCaptchaAlert((prev) => (prev && prev.campaignId === campaignId ? null : prev));
      }
    },
    [handleCheckHvideo],
  );

  const handleCancelScout = useCallback(async (campaignId?: string) => {
    cancelCooldownUntilRef.current = Date.now() + 5 * 60_000;
    try {
      await cancelScoutRun(campaignId);
      toast.info(
        campaignId ? "Đang dừng chiến dịch AI Scout..." : "Đang dừng tất cả chiến dịch AI Scout...",
      );
    } catch (e) {
      toast.fail({ title: "Không gửi được lệnh dừng AI Scout", detail: e });
    }
  }, []);

  const handleSyncPipeline = useCallback(
    async (triggerPublish?: boolean) => {
      if (syncingRef.current) return;
      syncingRef.current = true;
      setSyncingPipeline(true);
      try {
        const slots = computeStaggeredSlots(20);
        const res = await syncScoutPipeline(slots, triggerPublish);
        const [freshScout, freshOutbox] = await Promise.all([getScoutState(), scanOutbox()]);
        setScoutState(freshScout);
        setProjects(freshOutbox);
        await handleCheckHvideo();
        if (res.auto_scheduled.length > 0) {
          toast.ok(`Auto-Pipeline đã lên lịch ${res.auto_scheduled.length} video mới`);
        }
      } catch (e) {
        toast.fail({ title: "Lỗi đồng bộ dây chuyền Hvideo & Outbox", detail: e });
      } finally {
        syncingRef.current = false;
        setSyncingPipeline(false);
      }
    },
    [handleCheckHvideo],
  );

  useEffect(() => {
    void refreshAll();
    void getScoutState().then(setScoutState).catch(() => {});
    void handleCheckHvideo();
  }, []);

  useEffect(() => {
    let seq = persistedPublisherSession.scoutLogs.reduce((m, x) => Math.max(m, x.id), 0) + 1;
    let unlisten: (() => void) | undefined;
    void onScoutEvent((ev: ScoutEventPayload) => {
      if (!ev.message) return;
      const now = new Date();
      const ts = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}:${String(now.getSeconds()).padStart(2, "0")}`;
      setScoutLogs((prev) => [
        ...prev.slice(-140),
        {
          id: seq++,
          ts,
          platform: ev.platform || "scout",
          message: ev.message,
        },
      ]);
      if (ev.kind === "scout_captcha") {
        setCaptchaAlert({
          campaignId: ev.campaign_id || undefined,
          platform: ev.platform || undefined,
          message: ev.message,
        });
        toast.warn({
          title: `CAPTCHA ${(ev.platform || "Scout").toUpperCase()} — cần giải thủ công`,
          detail: ev.message,
        });
      } else if (ev.kind === "scout_log" && ev.message.includes("Đã giải xong CAPTCHA")) {
        setCaptchaAlert((prev) =>
          prev && (!ev.campaign_id || prev.campaignId === ev.campaign_id) ? null : prev,
        );
      }
      if (ev.campaign_id) {
        setRunningScoutCampaigns((prev) => {
          const cur = prev[ev.campaign_id];
          if (!cur) return prev;
          let stepBadge = cur.stepBadge;
          let stepText = cur.stepText;
          let nextPct = cur.percent;

          if (ev.kind === "scout_captcha") {
            stepBadge = "Chờ CAPTCHA";
            stepText = `Tạm dừng chờ giải CAPTCHA ${(ev.platform || "").toUpperCase()}...`;
          } else if (ev.kind === "scout_pushed") {
            stepBadge = "Bước 4/4";
            stepText = ev.message;
            nextPct = Math.max(nextPct, 94);
          } else {
            const msg = ev.message.trim();
            if (msg.includes("[Bước 1/4]")) {
              stepBadge = "Bước 1/4";
              stepText = msg.replace("[Bước 1/4]", "").trim();
              nextPct = Math.max(nextPct, 16);
            } else if (msg.includes("[Bước 2/4")) {
              const mPlat = msg.match(/\[Bước 2\/4(?:\s*·\s*(\d+)\/(\d+))?\]\s*(.*)/);
              const done = mPlat?.[1] ? Number(mPlat[1]) : 0;
              const tot = mPlat?.[2] ? Math.max(1, Number(mPlat[2])) : 1;
              const body = (mPlat?.[3] || msg).trim();
              const overallFrac = Math.min(1, Math.max(0, done / tot));
              stepBadge = "Bước 2/4";
              stepText = body;
              nextPct = Math.max(nextPct, Math.min(78, Math.round(24 + overallFrac * 54)));
            } else if (msg.includes("[Bước 3/4]")) {
              stepBadge = "Bước 3/4";
              stepText = msg.replace("[Bước 3/4]", "").trim();
              nextPct = Math.max(nextPct, 85);
            } else if (msg.includes("[Bước 4/4]")) {
              stepBadge = "Bước 4/4";
              stepText = msg.replace("[Bước 4/4]", "").trim();
              nextPct = Math.max(nextPct, 93);
            } else if (msg.includes("Đang kết nối CDP")) {
              stepBadge = "Bước 1/4";
              stepText = "Đang bật Profile ở chế độ ẩn...";
              nextPct = Math.max(nextPct, 12);
            } else if (msg.includes("Đã giải xong CAPTCHA")) {
              stepBadge = "Bước 2/4";
              stepText = msg;
            }
          }

          return {
            ...prev,
            [ev.campaign_id]: {
              ...cur,
              stepBadge,
              stepText,
              percent: nextPct,
            },
          };
        });
      }
    }).then((fn) => {
      unlisten = fn;
    });
    return () => {
      unlisten?.();
    };
  }, []);

  // 60s closed-loop background Auto-Pipeline scheduler
  useEffect(() => {
    if (!scoutState.settings.auto_pipeline_enabled) return;
    const tick = async () => {
      if (
        runningJobRef.current ||
        syncingRef.current ||
        Object.keys(runningScoutCampaignsRef.current).length > 0
      ) {
        return;
      }
      const now = Date.now();
      if (now >= cancelCooldownUntilRef.current) {
        const dueCampaigns = scoutStateRef.current.campaigns.filter(
          (c) =>
            c.enabled &&
            !runningScoutCampaignsRef.current[c.id] &&
            (c.last_run_ms === 0 || now - c.last_run_ms >= Math.max(5, c.interval_minutes) * 60_000),
        );
        if (dueCampaigns.length > 0) {
          await Promise.all(dueCampaigns.map((c) => handleRunScoutCampaign(c.id, false)));
        }
      }
      if (!runningJobRef.current && !syncingRef.current) {
        await handleSyncPipeline(true);
      }
    };
    const timer = setInterval(() => {
      void tick();
    }, 60_000);
    return () => clearInterval(timer);
  }, [scoutState.settings.auto_pipeline_enabled, handleRunScoutCampaign, handleSyncPipeline]);

  const hasActiveHvideoRender = useMemo(
    () => scoutState.candidates.some((c) => c.status === "queued_hvideo" || c.status === "rendering"),
    [scoutState.candidates],
  );

  // Fast 15s sync watcher while any candidate is rendering in Hvideo so Outbox auto-publishes immediately on completion
  useEffect(() => {
    if (!hasActiveHvideoRender) return;
    const timer = setInterval(() => {
      if (runningJobRef.current || syncingRef.current) return;
      void handleSyncPipeline();
    }, 15_000);
    return () => clearInterval(timer);
  }, [hasActiveHvideoRender, handleSyncPipeline]);

  useEffect(() => {
    let seq = persistedPublisherSession.scoutLogs.reduce((m, x) => Math.max(m, x.id), 0) + 1;
    let unlisten: (() => void) | undefined;
    void onPublisherEvent((ev: PublisherEventPayload) => {
      if (ev.status) {
        setLiveStatus((prev) => ({ ...prev, [`${ev.folder_name}:${ev.platform}`]: ev.status }));
      }
      if (ev.message) {
        const now = new Date();
        const ts = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}:${String(now.getSeconds()).padStart(2, "0")}`;
        setLogs((prev) => [
          ...prev.slice(-140),
          {
            id: seq++,
            ts,
            folder: ev.folder_name,
            platform: ev.platform,
            message: ev.message,
            kind: ev.kind,
          },
        ]);
      }
      if (ev.kind === "result" && ev.screenshot) {
        void readScreenshot(ev.screenshot)
          .then((dataUrl) => setPreviewImg({ label: `${ev.folder_name} · ${ev.platform}`, dataUrl }))
          .catch(() => {});
      }
      if (ev.kind === "result") {
        void scanOutbox().then(setProjects).catch(() => {});
      }
    }).then((fn) => {
      unlisten = fn;
    });
    return () => {
      unlisten?.();
    };
  }, []);

  const selectedProject = useMemo(
    () => projects.find((p) => p.folder_name === selectedFolder) ?? null,
    [projects, selectedFolder],
  );

  useEffect(() => {
    if (!selectedProject) return;
    setEditTitle(selectedProject.title);
    setEditCaption(selectedProject.full_caption);
    setEditHashtags(selectedProject.hashtags.join(" "));
    setEditSchedule(selectedProject.scheduled_at);
    setEditPublishNow(selectedProject.publish_now);
    setEditHook(selectedProject.hook_text ?? "");
    setEditCredit(selectedProject.credit ?? "");
    setEditSound(selectedProject.tiktok_sound ?? "");
    setEditSoundMatch(selectedProject.tiktok_sound_match ?? "");
    setEditSoundDb(String(selectedProject.tiktok_sound_db ?? -18));
    setEditYtVisibility(selectedProject.youtube_visibility || "public");
    setEditYtChannelId(selectedProject.youtube_channel_id ?? "");
    setEditFbPageId(selectedProject.facebook_page_id ?? "");
    setEditFbPageName(selectedProject.facebook_page_name ?? "");
    setEditIgHandle(selectedProject.instagram_handle ?? "");
    setEditThreadsHandle(selectedProject.threads_handle ?? "");

    const targets = new Set(selectedProject.target_platforms.map((p) => p.toLowerCase()));
    setSelectedPlatforms({
      tiktok: targets.has("tiktok"),
      youtube: targets.has("youtube"),
      facebook: targets.has("facebook"),
      instagram: targets.has("instagram"),
      threads: targets.has("threads"),
      x: targets.has("x"),
    });
  }, [selectedProject]);

  const scheduleCheck = useMemo(
    () => validateSchedule(editSchedule, editPublishNow, selectedPlatforms),
    [editSchedule, editPublishNow, selectedPlatforms],
  );

  const sourcePlatform = useMemo(
    () =>
      selectedProject
        ? detectSourcePlatform(selectedProject.source_url, selectedProject.scout_candidate_id)
        : null,
    [selectedProject],
  );

  const profileOptions = useMemo(
    () => [
      { label: "— Chọn Profile trình duyệt —", value: "" },
      ...profiles.map((p) => ({
        label: runningMap[p.id] ? `${p.name} (Đang chạy)` : p.name,
        value: p.id,
      })),
    ],
    [profiles, runningMap],
  );

  const effectiveProfileFor = (platform: PlatformId): string => {
    const specific = config.platform_profiles[platform];
    if (specific && specific.trim()) return specific;
    return config.default_profile_id ?? "";
  };

  const persistConfig = async (next: PublisherConfig, rescan = false) => {
    try {
      const saved = await savePublisherConfig(next);
      setConfig(saved);
      if (rescan) {
        const items = await scanOutbox();
        setProjects(items);
        toast.saved(`Đã quét thấy ${items.length} video từ Outbox`);
      } else {
        toast.saved("Đã lưu cấu hình Publisher");
      }
    } catch (e) {
      toast.fail({ title: "Lưu cấu hình thất bại", detail: e });
    }
  };

  const handleBrowseOutbox = async () => {
    const picked = await open({ directory: true, multiple: false, defaultPath: config.outbox_dir });
    if (typeof picked === "string" && picked.trim()) {
      await persistConfig({ ...config, outbox_dir: picked }, true);
    }
  };

  const handleBrowsePageDir = async () => {
    const picked = await open({
      directory: true,
      multiple: false,
      defaultPath: config.page_dir || config.outbox_dir,
    });
    if (typeof picked === "string" && picked.trim()) {
      await persistConfig({ ...config, page_dir: picked });
    }
  };

  const handleSavePreset = async () => {
    const name = newPresetName.trim();
    if (!name) return;
    const preset: NichePreset = {
      id: `preset-${Date.now()}`,
      name,
      default_profile_id: config.default_profile_id,
      platform_profiles: { ...config.platform_profiles },
    };
    const next = { ...config, niche_presets: [...config.niche_presets, preset] };
    await persistConfig(next);
    setNewPresetName("");
    setActivePresetId(preset.id);
  };

  const handleApplyPreset = async (presetId: string) => {
    setActivePresetId(presetId);
    const found = config.niche_presets.find((p) => p.id === presetId);
    if (!found) return;
    await persistConfig({
      ...config,
      default_profile_id: found.default_profile_id,
      platform_profiles: { ...found.platform_profiles },
    });
  };

  const handleOpenStudio = async (platform: PlatformId) => {
    const profId = effectiveProfileFor(platform);
    if (!profId) {
      toast.err(`Hãy chọn Profile cho ${platform} trước khi mở Studio.`);
      return;
    }
    try {
      const msg = await openStudio(profId, platform);
      toast.ok(msg);
    } catch (e) {
      toast.fail({ title: `Không mở được Studio ${platform}`, detail: e });
    }
  };

  const handleInspectStudio = async (platform: PlatformId) => {
    const profId = effectiveProfileFor(platform);
    if (!profId) {
      toast.err(`Hãy chọn Profile cho ${platform} trước khi kiểm tra.`);
      return;
    }
    setInspectingPlatform(platform);
    try {
      const idHint =
        platform === "youtube"
          ? editYtChannelId.trim() || config.youtube_channel_id.trim()
          : platform === "facebook" || platform === "instagram"
            ? editFbPageId.trim() || config.facebook_page_id.trim()
            : undefined;
      const nameHint =
        platform === "facebook" ? editFbPageName.trim() || config.facebook_page_name.trim() : undefined;
      const igHint =
        platform === "instagram" ? editIgHandle.trim() || config.instagram_handle.trim() : undefined;
      const threadsHint =
        platform === "threads" ? editThreadsHandle.trim() || config.threads_handle.trim() : undefined;
      const res = await inspectStudio(profId, platform, idHint, nameHint, igHint, threadsHint);
      setInspectResults((prev) => ({ ...prev, [platform]: res }));
      if (res.screenshot) {
        void readScreenshot(res.screenshot)
          .then((dataUrl) => setPreviewImg({ label: `Inspect · ${platform}`, dataUrl }))
          .catch(() => {});
      }
      if (platform === "youtube" && res.channel_id) {
        if (!editYtChannelId.trim()) setEditYtChannelId(res.channel_id);
        if (!config.youtube_channel_id.trim()) {
          void savePublisherConfig({ ...config, youtube_channel_id: res.channel_id })
            .then(setConfig)
            .catch(() => {});
        }
      }
      if ((platform === "facebook" || platform === "instagram") && res.channel_id) {
        if (!editFbPageId.trim()) setEditFbPageId(res.channel_id);
        if (!config.facebook_page_id.trim()) {
          void savePublisherConfig({ ...config, facebook_page_id: res.channel_id })
            .then(setConfig)
            .catch(() => {});
        }
      }
      if (res.blocked) {
        toast.warn({ title: `${platform}: Cần đăng nhập hoặc xác minh`, detail: res.message });
      } else {
        toast.ok(res.message);
      }
    } catch (e) {
      toast.fail({ title: `Lỗi kiểm tra Studio ${platform}`, detail: e });
    } finally {
      setInspectingPlatform(null);
    }
  };

  const parseSoundDb = (): number => {
    const parsed = Number.parseFloat(editSoundDb);
    if (Number.isNaN(parsed)) return -18;
    return Math.max(-60, Math.min(20, parsed));
  };

  const handleSaveCurrentManifest = async () => {
    if (!selectedProject) return;
    const tags = editHashtags
      .split(/[\s,]+/)
      .map((t) => t.trim())
      .filter(Boolean)
      .map((t) => (t.startsWith("#") ? t : `#${t}`));
    const targetPlatforms = ALL_PLATFORMS.filter((p) => selectedPlatforms[p.id]).map((p) => p.id);
    try {
      await saveManifest(selectedProject.project_dir, {
        title: editTitle.trim(),
        full_caption: editCaption,
        hashtags: tags,
        target_platforms: targetPlatforms,
        scheduled_at: editSchedule.trim(),
        publish_now: editPublishNow,
        hook_text: editHook.trim(),
        credit: editCredit.trim(),
        tiktok_sound: editSound.trim(),
        tiktok_sound_match: editSoundMatch.trim(),
        tiktok_sound_db: parseSoundDb(),
        youtube_visibility: editYtVisibility,
        youtube_channel_id: editYtChannelId.trim(),
        facebook_page_id: editFbPageId.trim(),
        facebook_page_name: editFbPageName.trim(),
        instagram_handle: editIgHandle.trim().replace(/^@+/, ""),
        threads_handle: editThreadsHandle.trim().replace(/^@+/, ""),
      });
      const items = await scanOutbox();
      setProjects(items);
      toast.saved(`Đã lưu manifest ${selectedProject.folder_name}`);
    } catch (e) {
      toast.fail({ title: "Lưu manifest thất bại", detail: e });
    }
  };

  const batchList = projects.filter((p) => batchFolders[p.folder_name]);

  const handleAutoStaggerBatch = async () => {
    if (batchList.length === 0) {
      toast.err("Hãy tích chọn các video trong Outbox trước khi tự chia lịch.");
      return;
    }
    const slots = computeStaggeredSlots(batchList.length);
    try {
      for (let i = 0; i < batchList.length; i++) {
        const proj = batchList[i];
        const slot = slots[i];
        await saveManifest(proj.project_dir, {
          title: proj.title,
          full_caption: proj.full_caption,
          hashtags: proj.hashtags,
          target_platforms: proj.target_platforms,
          scheduled_at: slot,
          publish_now: false,
          hook_text: proj.hook_text ?? "",
          credit: proj.credit ?? "",
          tiktok_sound: proj.tiktok_sound ?? "",
          tiktok_sound_match: proj.tiktok_sound_match ?? "",
          tiktok_sound_db: proj.tiktok_sound_db ?? -18,
          youtube_visibility: proj.youtube_visibility || "public",
          youtube_channel_id: proj.youtube_channel_id ?? "",
          facebook_page_id: proj.facebook_page_id ?? "",
          facebook_page_name: proj.facebook_page_name ?? "",
          instagram_handle: proj.instagram_handle ?? "",
          threads_handle: proj.threads_handle ?? "",
        });
        if (selectedProject && proj.folder_name === selectedProject.folder_name) {
          setEditSchedule(slot);
          setEditPublishNow(false);
        }
      }
      const items = await scanOutbox();
      setProjects(items);
      toast.saved(`Đã chia lịch khung giờ vàng cho ${batchList.length} video (${slots[0]} -> ${slots[slots.length - 1]})`);
    } catch (e) {
      toast.fail({ title: "Không chia được lịch hàng loạt", detail: e });
    }
  };

  const handlePausePublishing = useCallback(async (pauseAuto = true) => {
    pauseRequestedRef.current = true;
    cancelCooldownUntilRef.current = Date.now() + 5 * 60_000;
    try {
      await cancelPublishJob();
      if (pauseAuto && scoutStateRef.current.settings.auto_pipeline_enabled) {
        const saved = await saveScoutSettings({
          ...scoutStateRef.current.settings,
          auto_pipeline_enabled: false,
        });
        setScoutState((prev) => ({ ...prev, settings: saved }));
      }
      void scanOutbox().then(setProjects).catch(() => {});
      toast.info(
        pauseAuto
          ? "Đã tạm dừng đăng & tạm tắt Auto-Pipeline — anh có thể bấm Chạy lại sau bất cứ lúc nào."
          : "Đã dừng tiến trình đăng hiện tại.",
      );
    } catch (e) {
      toast.fail({ title: "Không tạm dừng được tiến trình đăng", detail: e });
    }
  }, []);

  const handleToggleAutoPipeline = useCallback(async () => {
    const cur = scoutStateRef.current.settings;
    if (cur.auto_pipeline_enabled) {
      await handlePausePublishing(true);
      return;
    }
    try {
      const saved = await saveScoutSettings({ ...cur, auto_pipeline_enabled: true });
      setScoutState((prev) => ({ ...prev, settings: saved }));
      toast.ok("Đã bật lại Auto-Pipeline 100% — Outbox sẽ tự động đăng/lên lịch theo lịch.");
    } catch (e) {
      toast.fail({ title: "Không bật được Auto-Pipeline", detail: e });
    }
  }, [handlePausePublishing]);

  const runProjects = async (list: OutboxProjectItem[]) => {
    const chosenPlatforms = ALL_PLATFORMS.filter((p) => selectedPlatforms[p.id]).map((p) => p.id);
    if (chosenPlatforms.length === 0) {
      toast.err("Hãy chọn ít nhất 1 nền tảng để chạy.");
      return;
    }
    if (list.length === 0) {
      toast.err("Không có video nào được chọn.");
      return;
    }
    pauseRequestedRef.current = false;
    setRunningJob(true);
    setLogs([]);
    try {
      for (let idx = 0; idx < list.length; idx++) {
        if (pauseRequestedRef.current) break;
        const proj = list[idx];
        const useCurrentEdits = selectedProject && proj.folder_name === selectedProject.folder_name;
        const publishNow = useCurrentEdits ? editPublishNow : proj.publish_now;
        const schedule = publishNow
          ? null
          : useCurrentEdits
            ? editSchedule.trim() || null
            : proj.scheduled_at || null;

        const res = await runPublishJob({
          project_dir: proj.project_dir,
          folder_name: proj.folder_name,
          platforms: chosenPlatforms,
          mode: runMode,
          schedule,
          publish_now: publishNow,
          profile_overrides: config.platform_profiles,
          tiktok_sound: (useCurrentEdits ? editSound : proj.tiktok_sound).trim() || null,
          tiktok_sound_match: (useCurrentEdits ? editSoundMatch : proj.tiktok_sound_match).trim() || null,
          tiktok_sound_db: useCurrentEdits ? parseSoundDb() : proj.tiktok_sound_db,
          youtube_visibility: useCurrentEdits ? editYtVisibility : proj.youtube_visibility || "public",
          youtube_channel_id:
            (useCurrentEdits ? editYtChannelId : proj.youtube_channel_id).trim() ||
            config.youtube_channel_id.trim() ||
            null,
          facebook_page_id:
            (useCurrentEdits ? editFbPageId : proj.facebook_page_id).trim() ||
            config.facebook_page_id.trim() ||
            null,
          facebook_page_name:
            (useCurrentEdits ? editFbPageName : proj.facebook_page_name).trim() ||
            config.facebook_page_name.trim() ||
            null,
          instagram_handle:
            ((useCurrentEdits ? editIgHandle : proj.instagram_handle).trim() ||
              config.instagram_handle.trim() ||
              "").replace(/^@+/, "") || null,
          threads_handle:
            ((useCurrentEdits ? editThreadsHandle : proj.threads_handle).trim() ||
              config.threads_handle.trim() ||
              "").replace(/^@+/, "") || null,
          hook_text: (useCurrentEdits ? editHook : proj.hook_text).trim() || null,
          credit: (useCurrentEdits ? editCredit : proj.credit).trim() || null,
        });

        const anyCancelled = pauseRequestedRef.current || res.some((r) => r.status === "cancelled");
        if (anyCancelled) {
          break;
        }
        const anyBlocked = res.some((r) => r.status === "blocked");
        const anyFailed = res.some((r) => r.status === "failed");
        if (anyBlocked) {
          toast.warn({
            title: `${proj.folder_name}: Cần xác minh thủ công trên trình duyệt`,
            detail: "Vui lòng đăng nhập hoặc hoàn thành CAPTCHA trên cửa sổ HBrowser.",
          });
        } else if (anyFailed) {
          toast.err(`${proj.folder_name}: Có nền tảng bị lỗi (xem log chi tiết)`);
        } else {
          toast.ok(`${proj.folder_name}: Hoàn tất ${res.length} nền tảng (${runMode})`);
        }

        if (idx < list.length - 1 && config.batch_delay_sec > 0) {
          await new Promise((resolve) => setTimeout(resolve, config.batch_delay_sec * 1000));
        }
      }
      const items = await scanOutbox();
      setProjects(items);
    } catch (e) {
      toast.fail({ title: "Lỗi khi chạy Publisher", detail: e });
    } finally {
      setRunningJob(false);
    }
  };

  const handleLoadHistoryShot = async (path: string, label: string) => {
    if (!path) return;
    try {
      const dataUrl = await readScreenshot(path);
      setPreviewImg({ label, dataUrl });
    } catch (e) {
      toast.fail({ title: "Không mở được ảnh chụp", detail: e });
    }
  };

  return (
    <>
      <PageHeader
        title="Hvideo Publisher"
        count={activeView === "scout" ? scoutState.candidates.length : projects.length}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {(runningJob || syncingPipeline) && (
              <Button
                size="xsmall"
                mode="filled"
                variant="error"
                leftIcon={<StopIcon className="size-3.5" />}
                onClick={() => void handlePausePublishing(true)}
              >
                Tạm dừng đăng ngay
              </Button>
            )}
            <Button
              size="xsmall"
              mode="stroke"
              variant={scoutState.settings.auto_pipeline_enabled ? "primary" : "neutral"}
              leftIcon={
                scoutState.settings.auto_pipeline_enabled ? (
                  <StopIcon className="size-3.5" />
                ) : (
                  <PlayIcon className="size-3.5" />
                )
              }
              onClick={() => void handleToggleAutoPipeline()}
            >
              {scoutState.settings.auto_pipeline_enabled
                ? "Auto đăng: Bật (Bấm dừng)"
                : "Auto đăng: Tạm dừng"}
            </Button>
            <SegmentControl
              fit
              size="xsmall"
              value={activeView}
              onChange={(v) => setActiveView(v as "scout" | "outbox")}
              items={[
                { label: `AI Niche Scout (${scoutState.campaigns.length})`, value: "scout" },
                { label: `Outbox & Đăng Đa Kênh (${projects.length})`, value: "outbox" },
              ]}
            />
            {activeView === "outbox" && (
              <Button
                size="xsmall"
                mode="stroke"
                variant="neutral"
                leftIcon={<RefreshIcon className="size-3.5" />}
                isLoading={loading}
                onClick={() => void refreshAll()}
              >
                Quét Outbox
              </Button>
            )}
          </div>
        }
      />
      <PageBody>
        {activeView === "scout" ? (
          <ScoutPanel
            scoutState={scoutState}
            setScoutState={setScoutState}
            hvideoHealth={hvideoHealth}
            config={config}
            profiles={profiles}
            runningCampaigns={runningScoutCampaigns}
            captchaAlert={captchaAlert}
            onDismissCaptchaAlert={() => setCaptchaAlert(null)}
            syncingPipeline={syncingPipeline}
            scoutLogs={scoutLogs}
            onCheckHvideo={handleCheckHvideo}
            onRunCampaign={handleRunScoutCampaign}
            onCancelScout={handleCancelScout}
            onSyncPipeline={() => handleSyncPipeline(true)}
            onRefreshOutbox={refreshAll}
          />
        ) : (
        <div className="flex flex-col gap-4">
          {/* Top Configuration: Outbox Path, Page Log, YouTube Channel & Profile Mapping */}
          <Card variant="surface" padding="md" className="flex flex-col gap-3">
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
              <div className="flex flex-col gap-1.5 lg:col-span-5">
                <span className="text-label font-medium text-text-strong-950">
                  Thư mục Hvideo Outbox
                </span>
                <div className="flex items-center gap-2">
                  <Input
                    inputSize="small"
                    technical
                    value={config.outbox_dir}
                    onChange={(e) => setConfig((c) => ({ ...c, outbox_dir: e.target.value }))}
                    placeholder="D:\Hvideo-Portable\workspace\outbox"
                    wrapperClassName="flex-1"
                  />
                  <Button
                    size="small"
                    mode="stroke"
                    variant="neutral"
                    leftIcon={<FolderIcon className="size-3.5" />}
                    onClick={() => void handleBrowseOutbox()}
                  >
                    Chọn
                  </Button>
                  <Button
                    size="small"
                    mode="filled"
                    variant="primary"
                    onClick={() => void persistConfig(config, true)}
                  >
                    Áp dụng
                  </Button>
                </div>
              </div>

              <div className="flex flex-col gap-1.5 lg:col-span-4">
                <span className="text-label font-medium text-text-strong-950">
                  Profile Niche mặc định (1 Profile / Chủ đề)
                </span>
                <div className="flex items-center gap-2">
                  <Select
                    size="small"
                    isSearchable
                    className="flex-1"
                    options={profileOptions}
                    value={config.default_profile_id ?? ""}
                    onChange={(val) =>
                      void persistConfig({ ...config, default_profile_id: val || null })
                    }
                  />
                  <Button
                    size="small"
                    mode="stroke"
                    variant="neutral"
                    onClick={() => setShowPlatformMap((v) => !v)}
                  >
                    {showPlatformMap ? "Ẩn Map" : "Map từng kênh"}
                  </Button>
                </div>
              </div>

              <div className="flex flex-col gap-1.5 lg:col-span-3">
                <span className="text-label font-medium text-text-strong-950">
                  Preset Niche đã lưu
                </span>
                <div className="flex items-center gap-2">
                  <Select
                    size="small"
                    className="flex-1"
                    options={[
                      { label: "Chọn preset...", value: "" },
                      ...config.niche_presets.map((p) => ({ label: p.name, value: p.id })),
                    ]}
                    value={activePresetId}
                    onChange={(val) => void handleApplyPreset(val)}
                  />
                  <Input
                    inputSize="small"
                    value={newPresetName}
                    onChange={(e) => setNewPresetName(e.target.value)}
                    placeholder="Tên preset mới"
                    wrapperClassName="w-28"
                  />
                  <Button
                    size="small"
                    mode="stroke"
                    variant="neutral"
                    onClick={() => void handleSavePreset()}
                  >
                    Lưu
                  </Button>
                </div>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 border-t border-stroke-soft-200 pt-3 lg:grid-cols-12">
              <div className="flex flex-col gap-1.5 lg:col-span-4">
                <span className="text-label font-medium text-text-strong-950">
                  Thư mục Page Log / Scoreboard (log.md & scoreboard.csv)
                </span>
                <div className="flex items-center gap-2">
                  <Input
                    inputSize="small"
                    technical
                    value={config.page_dir}
                    onChange={(e) => setConfig((c) => ({ ...c, page_dir: e.target.value }))}
                    placeholder="E:\Code linh tinh\HShort\vice-city-secrets"
                    wrapperClassName="flex-1"
                  />
                  <Button
                    size="small"
                    mode="stroke"
                    variant="neutral"
                    leftIcon={<FolderIcon className="size-3.5" />}
                    onClick={() => void handleBrowsePageDir()}
                  >
                    Chọn
                  </Button>
                </div>
              </div>

              <div className="flex flex-col gap-1.5 lg:col-span-3">
                <span className="text-label font-medium text-text-strong-950">
                  YouTube Channel ID (bỏ trống = tự dò)
                </span>
                <Input
                  inputSize="small"
                  technical
                  value={config.youtube_channel_id}
                  onChange={(e) => setConfig((c) => ({ ...c, youtube_channel_id: e.target.value }))}
                  placeholder="UC..."
                />
              </div>

              <div className="flex flex-col gap-1.5 lg:col-span-2">
                <span className="text-label font-medium text-text-strong-950">
                  FB Page Asset ID
                </span>
                <Input
                  inputSize="small"
                  technical
                  value={config.facebook_page_id}
                  onChange={(e) => setConfig((c) => ({ ...c, facebook_page_id: e.target.value }))}
                  placeholder="1361400550400459"
                />
              </div>

              <div className="flex flex-col gap-1.5 lg:col-span-3">
                <span className="text-label font-medium text-text-strong-950">
                  Tên Fanpage bảo vệ (Page Guard)
                </span>
                <div className="flex items-center gap-2">
                  <Input
                    inputSize="small"
                    value={config.facebook_page_name}
                    onChange={(e) => setConfig((c) => ({ ...c, facebook_page_name: e.target.value }))}
                    placeholder="Leonida Secrets"
                    wrapperClassName="flex-1"
                  />
                  <Button
                    size="small"
                    mode="stroke"
                    variant="neutral"
                    onClick={() => void persistConfig(config)}
                  >
                    Lưu
                  </Button>
                </div>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 border-t border-stroke-soft-200 pt-3 lg:grid-cols-12">
              <div className="flex flex-col gap-1.5 lg:col-span-5">
                <span className="text-label font-medium text-text-strong-950">
                  Instagram Handle mặc định (chỉ đăng IG trên MBS)
                </span>
                <Input
                  inputSize="small"
                  technical
                  value={config.instagram_handle}
                  onChange={(e) =>
                    setConfig((c) => ({ ...c, instagram_handle: e.target.value.replace(/^@+/, "") }))
                  }
                  placeholder="leonidasecrets88"
                />
              </div>

              <div className="flex flex-col gap-1.5 lg:col-span-5">
                <span className="text-label font-medium text-text-strong-950">
                  Threads Handle mặc định (threads.com/@handle)
                </span>
                <Input
                  inputSize="small"
                  technical
                  value={config.threads_handle}
                  onChange={(e) =>
                    setConfig((c) => ({ ...c, threads_handle: e.target.value.replace(/^@+/, "") }))
                  }
                  placeholder="leonidasecrets88"
                />
              </div>

              <div className="flex items-end lg:col-span-2">
                <Button
                  size="small"
                  mode="stroke"
                  variant="neutral"
                  className="w-full"
                  onClick={() => void persistConfig(config)}
                >
                  Lưu Handle IG/Threads
                </Button>
              </div>
            </div>

            {showPlatformMap && (
              <div className="grid grid-cols-1 gap-2 border-t border-stroke-soft-200 pt-3 md:grid-cols-2 xl:grid-cols-3">
                {ALL_PLATFORMS.map((plat) => {
                  const val = config.platform_profiles[plat.id] ?? "";
                  return (
                    <div
                      key={plat.id}
                      className="flex items-center gap-2 rounded-control bg-bg-weak-50 px-2.5 py-2"
                    >
                      <span className="w-28 shrink-0 text-label font-medium text-text-strong-950">
                        {plat.label}
                      </span>
                      <Select
                        size="xsmall"
                        isSearchable
                        className="min-w-0 flex-1"
                        options={[
                          { label: "Dùng mặc định", value: "" },
                          ...profiles.map((p) => ({ label: p.name, value: p.id })),
                        ]}
                        value={val}
                        onChange={(nextVal) =>
                          void persistConfig({
                            ...config,
                            platform_profiles: { ...config.platform_profiles, [plat.id]: nextVal },
                          })
                        }
                      />
                      <Button
                        size="2xsmall"
                        mode="stroke"
                        variant="neutral"
                        rightIcon={<ExternalLinkIcon className="size-3" />}
                        onClick={() => void handleOpenStudio(plat.id)}
                      >
                        Mở
                      </Button>
                    </div>
                  );
                })}
              </div>
            )}
          </Card>

          {/* Main Workspace: Outbox List (Left) + Inspector & Live Runner (Right) */}
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
            {/* Left Column: Outbox Queue */}
            <Card variant="surface" padding="sm" className="flex flex-col gap-2 xl:col-span-5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stroke-soft-200 px-2 pb-2">
                <span className="text-label font-semibold text-text-strong-950">
                  Danh sách Outbox ({projects.length})
                </span>
                <div className="flex flex-wrap items-center gap-1.5">
                  {batchList.length > 0 && (
                    <Button
                      size="2xsmall"
                      mode="stroke"
                      variant="primary"
                      onClick={() => void handleAutoStaggerBatch()}
                    >
                      Tự chia lịch giờ vàng ({batchList.length})
                    </Button>
                  )}
                  <Button
                    size="2xsmall"
                    mode="ghost"
                    variant="neutral"
                    onClick={() => {
                      const allChecked = projects.length > 0 && batchList.length === projects.length;
                      const next: Record<string, boolean> = {};
                      if (!allChecked) {
                        for (const p of projects) next[p.folder_name] = true;
                      }
                      setBatchFolders(next);
                    }}
                  >
                    {batchList.length === projects.length && projects.length > 0 ? "Bỏ chọn hết" : "Chọn tất cả"}
                  </Button>
                </div>
              </div>

              {projects.length === 0 ? (
                <div className="p-6 text-center text-ui text-text-sub-600">
                  Chưa thấy gói video nào trong <code>{config.outbox_dir}</code>. Hãy xuất video sang
                  Outbox từ Hvideo rồi bấm <strong>Quét Outbox</strong>.
                </div>
              ) : (
                <div className="flex max-h-[720px] flex-col gap-2 overflow-y-auto pr-1">
                  {projects.map((item) => {
                    const isSelected = selectedProject?.folder_name === item.folder_name;
                    return (
                      <div
                        key={item.folder_name}
                        onClick={() => setSelectedFolder(item.folder_name)}
                        className={cn(
                          "cursor-pointer rounded-control border p-3 transition-colors",
                          isSelected
                            ? "border-primary-base bg-bg-weak-50"
                            : "border-stroke-soft-200 bg-bg-white-0 hover:bg-bg-weak-50",
                        )}
                      >
                        <div className="flex items-start gap-2.5">
                          <div onClick={(e) => e.stopPropagation()} className="pt-0.5">
                            <Checkbox
                              hitArea={false}
                              checked={!!batchFolders[item.folder_name]}
                              onCheckedChange={(chk) =>
                                setBatchFolders((prev) => ({ ...prev, [item.folder_name]: chk }))
                              }
                            />
                          </div>
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="font-mono text-caption text-text-sub-600">
                                {item.folder_name}
                              </span>
                              {item.qa_score !== null && (
                                <Badge
                                  size="small"
                                  color={item.qa_verdict === "pass" ? "success" : "warning"}
                                >
                                  QA {item.qa_score}
                                </Badge>
                              )}
                              <Badge size="small" color={item.video_exists ? "information" : "error"}>
                                {item.video_exists ? "MP4 OK" : "Thiếu video"}
                              </Badge>
                              {!item.publish_now && item.scheduled_at && (
                                <Badge size="small" color="gray">
                                  {item.scheduled_at}
                                </Badge>
                              )}
                              {item.niche_id && (
                                <Badge size="small" color="primary">
                                  {config.niche_presets.find((n) => n.id === item.niche_id)?.name ?? item.niche_id}
                                </Badge>
                              )}
                              {item.auto_schedule && (
                                <Badge size="small" color="information">
                                  Auto-Schedule
                                </Badge>
                              )}
                            </div>
                            <div className="mt-1 line-clamp-2 text-ui font-medium text-text-strong-950">
                              {item.title || "(Chưa có tiêu đề)"}
                            </div>
                            {item.hook_text && (
                              <div className="mt-0.5 truncate text-caption text-text-sub-600">
                                Hook: {item.hook_text}
                              </div>
                            )}
                            <div className="mt-2 flex flex-wrap gap-1">
                              {ALL_PLATFORMS.filter(
                                (pl) =>
                                  item.target_platforms.includes(pl.id) ||
                                  Boolean(item.history[pl.id]) ||
                                  Boolean(liveStatus[`${item.folder_name}:${pl.id}`]),
                              ).map((pl) => {
                                const st =
                                  liveStatus[`${item.folder_name}:${pl.id}`] ??
                                  item.history[pl.id]?.status;
                                return (
                                  <Badge key={pl.id} size="small" color={statusBadgeColor(st)}>
                                    {pl.short}: {statusLabel(st)}
                                  </Badge>
                                );
                              })}
                            </div>
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </Card>

            {/* Right Column: Project Editor, Platform Controls & Live Motion Console */}
            <Card variant="surface" padding="md" className="flex flex-col gap-3 xl:col-span-7">
              {!selectedProject ? (
                <div className="p-8 text-center text-ui text-text-sub-600">
                  Chọn một project bên trái để chỉnh sửa caption, gán lịch đăng hoặc chạy tự động.
                </div>
              ) : (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stroke-soft-200 pb-2">
                    <div>
                      <div className="text-label font-semibold text-text-strong-950">
                        {selectedProject.folder_name}
                      </div>
                      <div className="font-mono text-caption text-text-sub-600">
                        {selectedProject.video_path}
                      </div>
                    </div>
                    <Button
                      size="xsmall"
                      mode="stroke"
                      variant="neutral"
                      leftIcon={<SaveIcon className="size-3.5" />}
                      onClick={() => void handleSaveCurrentManifest()}
                    >
                      Lưu Manifest
                    </Button>
                  </div>

                  <div className="grid grid-cols-1 gap-3">
                    <Input
                      label="Tiêu đề (Title — YouTube Shorts / X)"
                      inputSize="small"
                      value={editTitle}
                      onChange={(e) => setEditTitle(e.target.value)}
                    />
                    <Textarea
                      label="Full Caption (TikTok / Facebook / Instagram / Threads / YouTube Mô tả)"
                      rows={3}
                      value={editCaption}
                      onChange={(e) => setEditCaption(e.target.value)}
                    />
                    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                      <Input
                        label="Hook (ghi vào log / scoreboard)"
                        inputSize="small"
                        value={editHook}
                        onChange={(e) => setEditHook(e.target.value)}
                        placeholder="Hook mở đầu..."
                      />
                      <Input
                        label="Credit / Nguồn gốc (@creator)"
                        inputSize="small"
                        value={editCredit}
                        onChange={(e) => setEditCredit(e.target.value)}
                        placeholder="@DubStepZz"
                      />
                    </div>
                    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                      <Input
                        label="Hashtags"
                        inputSize="small"
                        value={editHashtags}
                        onChange={(e) => setEditHashtags(e.target.value)}
                      />
                      <div className="flex flex-col gap-1.5">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-label font-medium text-text-strong-950">
                            Lịch đăng (YYYY-MM-DD HH:MM)
                          </span>
                          <Badge size="small" color={scheduleCheck.color}>
                            {scheduleCheck.text}
                          </Badge>
                        </div>
                        <Input
                          inputSize="small"
                          disabled={editPublishNow}
                          value={editSchedule}
                          onChange={(e) => setEditSchedule(e.target.value)}
                          placeholder="2026-11-22 21:00"
                        />
                        <Checkbox
                          label="Đăng ngay (bỏ qua hẹn giờ)"
                          checked={editPublishNow}
                          onCheckedChange={setEditPublishNow}
                        />
                        <div className="flex flex-wrap gap-1 pt-0.5">
                          <Button
                            size="2xsmall"
                            mode="stroke"
                            variant="neutral"
                            onClick={() => {
                              setEditPublishNow(false);
                              setEditSchedule(formatScheduleDt(roundUpTo5Min(new Date(Date.now() + 30 * 60_000))));
                            }}
                          >
                            +30p
                          </Button>
                          {PRIME_SLOTS.map((slot) => (
                            <Button
                              key={slot.label}
                              size="2xsmall"
                              mode="stroke"
                              variant="neutral"
                              onClick={() => {
                                setEditPublishNow(false);
                                setEditSchedule(formatScheduleDt(nextPrimeSlot(slot.hour, slot.minute)));
                              }}
                            >
                              {slot.label}
                            </Button>
                          ))}
                        </div>
                      </div>
                    </div>
                  </div>

                  {/* TikTok Studio Sound & YouTube Shorts Options */}
                  <div className="grid grid-cols-1 gap-3 rounded-control border border-stroke-soft-200 bg-bg-weak-50 p-3 md:grid-cols-12">
                    <div className="flex flex-col gap-2 md:col-span-7">
                      <span className="text-label font-semibold text-text-strong-950">
                        Âm thanh TikTok Studio (tùy chọn)
                      </span>
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                        <Input
                          label="Tìm nhạc (--sound)"
                          inputSize="xsmall"
                          value={editSound}
                          onChange={(e) => setEditSound(e.target.value)}
                          placeholder="GTA 6 Vice City"
                        />
                        <Input
                          label="Khớp tên bài"
                          inputSize="xsmall"
                          value={editSoundMatch}
                          onChange={(e) => setEditSoundMatch(e.target.value)}
                          placeholder="Vice City Theme"
                        />
                        <Input
                          label="Âm lượng (dB)"
                          inputSize="xsmall"
                          technical
                          value={editSoundDb}
                          onChange={(e) => setEditSoundDb(e.target.value)}
                          placeholder="-18"
                        />
                      </div>
                      <span className="text-caption text-text-sub-600">
                        Mặc định -18 dB (~12.6% biên độ) để nhạc nền không át giọng thoại.
                      </span>
                    </div>

                    <div className="flex flex-col gap-2 md:col-span-5">
                      <span className="text-label font-semibold text-text-strong-950">
                        Cấu hình YouTube Shorts
                      </span>
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                        <div className="flex flex-col gap-1">
                          <span className="text-caption font-medium text-text-strong-950">Chế độ</span>
                          <Select
                            size="xsmall"
                            options={[
                              { label: "Công khai (Public)", value: "public" },
                              { label: "Không công khai", value: "unlisted" },
                              { label: "Riêng tư (Private)", value: "private" },
                            ]}
                            value={editYtVisibility}
                            onChange={(val) => setEditYtVisibility(val || "public")}
                          />
                        </div>
                        <Input
                          label="Channel ID"
                          inputSize="xsmall"
                          technical
                          value={editYtChannelId}
                          onChange={(e) => setEditYtChannelId(e.target.value)}
                          placeholder={config.youtube_channel_id || "Tự nhận diện"}
                        />
                      </div>
                    </div>

                    <div className="flex flex-col gap-2 border-t border-stroke-soft-200 pt-2 md:col-span-12">
                      <span className="text-label font-semibold text-text-strong-950">
                        Cấu hình Meta Business Suite (Facebook & Instagram Reels) + Threads
                      </span>
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
                        <Input
                          label="FB Page Asset ID (asset_id MBS)"
                          inputSize="xsmall"
                          technical
                          value={editFbPageId}
                          onChange={(e) => setEditFbPageId(e.target.value)}
                          placeholder={config.facebook_page_id || "Tự dò hoặc VD: 1361400550400459"}
                        />
                        <Input
                          label="Tên Fanpage (Page Guard)"
                          inputSize="xsmall"
                          value={editFbPageName}
                          onChange={(e) => setEditFbPageName(e.target.value)}
                          placeholder={config.facebook_page_name || "Leonida Secrets"}
                        />
                        <Input
                          label="Instagram Handle (IG-only)"
                          inputSize="xsmall"
                          technical
                          value={editIgHandle}
                          onChange={(e) => setEditIgHandle(e.target.value.replace(/^@+/, ""))}
                          placeholder={config.instagram_handle || "leonidasecrets88"}
                        />
                        <Input
                          label="Threads Handle (@username)"
                          inputSize="xsmall"
                          technical
                          value={editThreadsHandle}
                          onChange={(e) => setEditThreadsHandle(e.target.value.replace(/^@+/, ""))}
                          placeholder={config.threads_handle || "leonidasecrets88"}
                        />
                      </div>
                      <span className="text-caption text-text-sub-600">
                        Instagram luôn bỏ chọn Facebook để tránh đăng chéo; Threads hỗ trợ hẹn lịch từ 15 phút tới 75 ngày.
                      </span>
                    </div>
                  </div>

                  {/* Platforms + Mode Selection */}
                  <div className="flex flex-col gap-2 rounded-control bg-bg-weak-50 p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-label font-medium text-text-strong-950">
                        Nền tảng đích
                      </span>
                      <SegmentControl
                        fit
                        size="xsmall"
                        value={runMode}
                        onChange={(v) => setRunMode(v as PublishMode)}
                        items={[
                          { label: "Dry-run Preview", value: "preview" },
                          { label: "Lưu Bản Nháp", value: "draft" },
                          { label: "Đăng / Hẹn Lịch", value: "publish" },
                        ]}
                      />
                    </div>

                    {sourcePlatform && selectedPlatforms[sourcePlatform] && (
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-control border border-warning-base bg-warning-lighter/30 px-2.5 py-1.5">
                        <div className="flex flex-wrap items-center gap-2 text-caption text-text-strong-950">
                          <Badge size="small" color="warning">
                            Trùng nền tảng nguồn:{" "}
                            {ALL_PLATFORMS.find((p) => p.id === sourcePlatform)?.short ?? sourcePlatform}
                          </Badge>
                          <span>Đăng ngược lại kênh nguồn dễ bị đánh trùng lặp nội dung.</span>
                        </div>
                        <Button
                          size="2xsmall"
                          mode="stroke"
                          variant="neutral"
                          onClick={() =>
                            setSelectedPlatforms((prev) => ({ ...prev, [sourcePlatform]: false }))
                          }
                        >
                          Bỏ kênh trùng nguồn
                        </Button>
                      </div>
                    )}

                    <div className="grid grid-cols-2 gap-2 pt-1 sm:grid-cols-3">
                      {ALL_PLATFORMS.map((pl) => {
                        const hist = selectedProject.history[pl.id];
                        const insp = inspectResults[pl.id];
                        const profId = effectiveProfileFor(pl.id);
                        const profName = profiles.find((p) => p.id === profId)?.name ?? "Chưa gán";
                        return (
                          <div
                            key={pl.id}
                            className="flex flex-col gap-1 rounded-control border border-stroke-soft-200 bg-bg-white-0 px-2.5 py-2"
                          >
                            <div className="flex items-center justify-between gap-1">
                              <Checkbox
                                hitArea={false}
                                label={pl.short}
                                checked={selectedPlatforms[pl.id]}
                                onCheckedChange={(chk) =>
                                  setSelectedPlatforms((prev) => ({ ...prev, [pl.id]: chk }))
                                }
                              />
                              <div className="flex items-center gap-2">
                                <button
                                  type="button"
                                  disabled={inspectingPlatform === pl.id}
                                  className="text-caption text-text-sub-600 hover:text-primary-text hover:underline disabled:opacity-50"
                                  onClick={() => void handleInspectStudio(pl.id)}
                                >
                                  {inspectingPlatform === pl.id ? "Đang quét..." : "Kiểm tra"}
                                </button>
                                <button
                                  type="button"
                                  className="text-caption text-primary-text hover:underline"
                                  onClick={() => void handleOpenStudio(pl.id)}
                                >
                                  Mở Studio
                                </button>
                              </div>
                            </div>
                            <div className="truncate text-caption text-text-sub-600">
                              Profile: {profName}
                            </div>
                            {insp && (
                              <div className="truncate text-caption">
                                <Badge size="small" color={insp.blocked ? "warning" : "success"}>
                                  {insp.blocked
                                    ? "Chưa login / Verify"
                                    : insp.platform === "youtube" && insp.channel_id
                                      ? `${insp.channel_id.slice(0, 12)}… · ${insp.shorts_count ?? 0} Shorts`
                                      : insp.platform === "facebook" && insp.channel_id
                                        ? `${insp.channel_id} · ${insp.shorts_count ?? 0} bài hẹn`
                                        : insp.platform === "instagram"
                                          ? `@${(editIgHandle || config.instagram_handle || "IG").replace(/^@/, "")} · ${insp.shorts_count ?? 0} IG bài hẹn`
                                          : insp.platform === "threads"
                                            ? `${insp.channel_id || `@${(editThreadsHandle || config.threads_handle || "Threads").replace(/^@/, "")}`} · ${insp.shorts_count ?? 0} mốc hẹn`
                                            : "Sẵn sàng"}
                                </Badge>
                              </div>
                            )}
                            {hist?.screenshot_path && (
                              <button
                                type="button"
                                className="text-left text-caption text-information-text hover:underline"
                                onClick={() =>
                                  void handleLoadHistoryShot(
                                    hist.screenshot_path,
                                    `${selectedProject.folder_name} · ${pl.short}`,
                                  )
                                }
                              >
                                Xem ảnh kết quả ({statusLabel(hist.status)})
                              </button>
                            )}
                          </div>
                        );
                      })}
                    </div>

                    <div className="flex flex-wrap items-center gap-2 pt-2">
                      <Button
                        size="small"
                        mode="filled"
                        variant="primary"
                        leftIcon={<PlayIcon className="size-3.5" />}
                        isLoading={runningJob || syncingPipeline}
                        disabled={!selectedProject.video_exists || runningJob || syncingPipeline}
                        onClick={() => void runProjects([selectedProject])}
                      >
                        Chạy Project Này (Patchright + Motion)
                      </Button>

                      {batchList.length > 0 && (
                        <Button
                          size="small"
                          mode="stroke"
                          variant="primary"
                          leftIcon={<PlayIcon className="size-3.5" />}
                          disabled={runningJob || syncingPipeline}
                          onClick={() => void runProjects(batchList)}
                        >
                          Chạy Hàng Loạt ({batchList.length} video)
                        </Button>
                      )}

                      {(runningJob || syncingPipeline) && (
                        <Button
                          size="small"
                          mode="stroke"
                          variant="error"
                          leftIcon={<StopIcon className="size-3.5" />}
                          onClick={() => void handlePausePublishing(true)}
                        >
                          Tạm dừng đăng (Chạy lại sau)
                        </Button>
                      )}
                    </div>
                  </div>

                  {/* Live Motion Logs & Screenshot Preview */}
                  <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                    <div className="flex flex-col gap-1">
                      <span className="text-label font-medium text-text-strong-950">
                        Nhật ký thao tác người thật (Motion CDP)
                      </span>
                      <div className="h-44 overflow-y-auto rounded-control border border-stroke-soft-200 bg-bg-weak-50 p-2 font-mono text-caption text-text-strong-950">
                        {logs.length === 0 ? (
                          <span className="text-text-sub-600">
                            Chưa có log chạy. Nhấn "Chạy Project Này" để theo dõi trực tiếp các
                            bước Motion.glideTo / tap / enterText.
                          </span>
                        ) : (
                          logs.map((l) => (
                            <div key={l.id} className="leading-snug">
                              <span className="text-text-sub-600">[{l.ts}]</span>{" "}
                              <span className="font-semibold text-primary-text">
                                [{l.platform}]
                              </span>{" "}
                              {l.message}
                            </div>
                          ))
                        )}
                      </div>
                    </div>

                    <div className="flex flex-col gap-1">
                      <span className="text-label font-medium text-text-strong-950">
                        Ảnh chụp xác nhận {previewImg ? `(${previewImg.label})` : ""}
                      </span>
                      <div className="flex h-44 items-center justify-center overflow-hidden rounded-control border border-stroke-soft-200 bg-bg-weak-50">
                        {previewImg ? (
                          <img
                            src={previewImg.dataUrl}
                            alt={previewImg.label}
                            className="h-full w-full object-contain"
                          />
                        ) : (
                          <span className="text-caption text-text-sub-600">
                            Ảnh chụp màn hình kết quả sẽ hiển thị tại đây.
                          </span>
                        )}
                      </div>
                    </div>
                  </div>
                </>
              )}
            </Card>
          </div>
        </div>
        )}
      </PageBody>
    </>
  );
}
