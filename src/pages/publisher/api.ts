import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

export type PlatformId = "tiktok" | "youtube" | "facebook" | "instagram" | "threads" | "x";

export const ALL_PLATFORMS: { id: PlatformId; label: string; short: string }[] = [
  { id: "tiktok", label: "TikTok Studio", short: "TikTok" },
  { id: "youtube", label: "YouTube Shorts", short: "YouTube" },
  { id: "facebook", label: "Facebook Reels", short: "Facebook" },
  { id: "instagram", label: "Instagram Reels", short: "Instagram" },
  { id: "threads", label: "Threads", short: "Threads" },
  { id: "x", label: "X (Twitter)", short: "X" },
];

export type PublishMode = "preview" | "draft" | "publish";

export type NichePreset = {
  id: string;
  name: string;
  default_profile_id: string | null;
  platform_profiles: Record<string, string>;
};

export type PublisherConfig = {
  outbox_dir: string;
  default_profile_id: string | null;
  platform_profiles: Record<string, string>;
  niche_presets: NichePreset[];
  default_mode: string;
  page_dir: string;
  youtube_channel_id: string;
  facebook_page_id: string;
  facebook_page_name: string;
  instagram_handle: string;
  threads_handle: string;
  batch_delay_sec: number;
};

export type PublishRecord = {
  project_folder: string;
  platform: string;
  status: string;
  mode: string;
  profile_id: string;
  updated_at_ms: number;
  message: string;
  screenshot_path: string;
  scheduled_at: string;
};

export type OutboxProjectItem = {
  folder_name: string;
  project_dir: string;
  manifest_path: string;
  project_id: number | null;
  exported_at: string;
  title: string;
  description: string;
  hashtags: string[];
  full_caption: string;
  hook_text: string;
  recap_text: string;
  thumbnail_hook: string;
  target_platforms: string[];
  scheduled_at: string;
  publish_now: boolean;
  video_path: string;
  video_exists: boolean;
  thumbnail_path: string;
  thumbnail_exists: boolean;
  srt_path: string;
  caption_path: string;
  source_url: string;
  qa_score: number | null;
  qa_verdict: string;
  credit: string;
  tiktok_sound: string;
  tiktok_sound_match: string;
  tiktok_sound_db: number;
  youtube_visibility: string;
  youtube_channel_id: string;
  facebook_page_id: string;
  facebook_page_name: string;
  instagram_handle: string;
  threads_handle: string;
  niche_id: string;
  scout_campaign_id: string;
  scout_candidate_id: string;
  auto_schedule: boolean;
  history: Record<string, PublishRecord>;
};

export type ManifestUpdatePayload = {
  title: string;
  full_caption: string;
  hashtags: string[];
  target_platforms: string[];
  scheduled_at: string;
  publish_now: boolean;
  hook_text: string;
  credit: string;
  tiktok_sound: string;
  tiktok_sound_match: string;
  tiktok_sound_db: number;
  youtube_visibility: string;
  youtube_channel_id: string;
  facebook_page_id: string;
  facebook_page_name: string;
  instagram_handle: string;
  threads_handle: string;
};

export type RunPublishRequest = {
  project_dir: string;
  folder_name: string;
  platforms: string[];
  mode: PublishMode;
  schedule?: string | null;
  publish_now: boolean;
  profile_overrides: Record<string, string>;
  tiktok_sound?: string | null;
  tiktok_sound_match?: string | null;
  tiktok_sound_db?: number | null;
  youtube_visibility?: string | null;
  youtube_channel_id?: string | null;
  facebook_page_id?: string | null;
  facebook_page_name?: string | null;
  instagram_handle?: string | null;
  threads_handle?: string | null;
  hook_text?: string | null;
  credit?: string | null;
};

export type StudioInspectResult = {
  platform: string;
  blocked: boolean;
  message: string;
  url: string;
  channel_id: string;
  shorts_count: number | null;
  screenshot: string;
};

export type PublisherEventPayload = {
  kind: "log" | "status" | "result" | string;
  folder_name: string;
  platform: string;
  status: string;
  message: string;
  screenshot: string;
};

export const getPublisherConfig = () => invoke<PublisherConfig>("publisher_get_config");
export const savePublisherConfig = (config: PublisherConfig) =>
  invoke<PublisherConfig>("publisher_save_config", { config });
export const scanOutbox = () => invoke<OutboxProjectItem[]>("publisher_scan_outbox");
export const saveManifest = (projectDir: string, patch: ManifestUpdatePayload) =>
  invoke<void>("publisher_save_manifest", { projectDir, patch });
export const readScreenshot = (path: string) =>
  invoke<string>("publisher_read_screenshot", { path });
export const openStudio = (profileId: string, platform: string) =>
  invoke<string>("publisher_open_studio", { profileId, platform });
export const inspectStudio = (
  profileId: string,
  platform: string,
  channelId?: string,
  pageName?: string,
  igHandle?: string,
  threadsHandle?: string,
) =>
  invoke<StudioInspectResult>("publisher_inspect_studio", {
    profileId,
    platform,
    channelId: channelId?.trim() || null,
    pageName: pageName?.trim() || null,
    igHandle: igHandle?.trim() || null,
    threadsHandle: threadsHandle?.trim() || null,
  });
export const runPublishJob = (req: RunPublishRequest) =>
  invoke<PublishRecord[]>("publisher_run_job", { req });
export const cancelPublishJob = () => invoke<void>("publisher_cancel_job");

export const onPublisherEvent = (cb: (payload: PublisherEventPayload) => void): Promise<UnlistenFn> =>
  listen<PublisherEventPayload>("publisher:event", (e) => cb(e.payload));

// ---------------------------------------------------------------------------
// AI Niche Scout & Auto-Pipeline API
// ---------------------------------------------------------------------------

export type ScoutPlatformId =
  | "tiktok"
  | "douyin"
  | "youtube"
  | "facebook"
  | "bilibili"
  | "xiaohongshu";

export const ALL_SCOUT_PLATFORMS: { id: ScoutPlatformId; label: string; short: string }[] = [
  { id: "tiktok", label: "TikTok", short: "TikTok" },
  { id: "douyin", label: "Douyin (抖音)", short: "Douyin" },
  { id: "youtube", label: "YouTube & Shorts", short: "YouTube" },
  { id: "facebook", label: "Facebook Reels", short: "FB Reels" },
  { id: "bilibili", label: "Bilibili", short: "Bilibili" },
  { id: "xiaohongshu", label: "Xiaohongshu (小红书)", short: "XHS" },
];

export type ScoutSettings = {
  hvideo_url: string;
  hvideo_exe_path: string;
  auto_pipeline_enabled: boolean;
  auto_publish_mode: PublishMode | string;
};

export type ScoutCampaign = {
  id: string;
  name: string;
  niche_preset_id: string;
  profile_id: string;
  platforms: ScoutPlatformId[];
  keywords: string[];
  channel_urls: string[];
  min_viral_score: number;
  max_per_run: number;
  interval_minutes: number;
  auto_push_hvideo: boolean;
  auto_schedule_publish: boolean;
  target_publish_platforms: string[];
  max_age_hours: number;
  max_duration_sec?: number;
  per_source_limit: number;
  enabled: boolean;
  last_run_ms: number;
  auto_ai_keywords: boolean;
  last_ai_summary?: string;
  trending_angles?: string[];
  target_lang?: "vi" | "en" | string;
  avoid_same_platform_repost?: boolean;
  highlight_mode?: boolean;
  tts_engine?: string;
};

export type ScoutStrategySuggestion = {
  normalized_niche: string;
  keywords: string[];
  competitor_channels: string[];
  trending_angles: string[];
  summary: string;
  history_count: number;
};

export type ScoutCandidate = {
  id: string;
  campaign_id: string;
  niche_id: string;
  platform: ScoutPlatformId | string;
  url: string;
  download_url: string;
  title: string;
  author: string;
  author_url: string;
  thumbnail_url: string;
  views: number;
  likes: number;
  comments: number;
  shares: number;
  duration_sec: number;
  published_at: number;
  age_hours: number;
  views_per_hour: number;
  engagement_rate: number;
  has_heatmap: boolean;
  base_viral_score: number;
  viral_score: number;
  ai_verdict: "must_make" | "promising" | "skip" | "pending" | string;
  ai_title_vi: string;
  ai_hook_vi: string;
  ai_hashtags: string[];
  ai_reason: string;
  hvideo_project_id: number | null;
  status:
    | "discovered"
    | "queued_hvideo"
    | "rendering"
    | "paused"
    | "ready_outbox"
    | "scheduled"
    | "published"
    | "failed"
    | string;
  discovered_at_ms: number;
};

export type ScoutState = {
  settings: ScoutSettings;
  campaigns: ScoutCampaign[];
  candidates: ScoutCandidate[];
  seen_ids: string[];
};

export type ScoutPushResult = {
  state: ScoutState;
  pushed_count: number;
  skipped_duplicates: number;
  linked_existing: number;
  skipped_titles: string[];
  errors: string[];
};

export type HvideoJobSummary = {
  id: number;
  title: string;
  status: string;
  current_stage: number;
  progress_percent: number;
  status_message: string;
  error_message: string;
  source_url: string;
  scout_candidate_id: string;
  scout_campaign_id: string;
  elapsed_sec: number | null;
  eta_sec: number | null;
  updated_at: string;
  is_active: boolean;
};

export type HvideoJobsSnapshot = {
  online: boolean;
  url: string;
  total_count: number;
  active_count: number;
  paused_count: number;
  jobs: HvideoJobSummary[];
};

export type HvideoControlAction = "pause" | "resume" | "delete" | "pause_all";

export type HvideoControlResult = {
  ok: boolean;
  action: string;
  project_id: number;
  pending: boolean;
  message: string;
  state: ScoutState | null;
};

export type HvideoShutdownResult = {
  stopped: boolean;
  pid: number | null;
  message: string;
};

export type ScoutEventPayload = {
  kind: string;
  campaign_id: string;
  platform: string;
  message: string;
  candidate_id: string;
  project_id: number | null;
};

export type ScoutHvideoHealth = {
  online: boolean;
  url: string;
  service?: string;
  project_count: number;
};

export type ScoutSyncResult = {
  hvideo_online: boolean;
  active_hvideo_jobs: number;
  updated_candidates: number;
  auto_scheduled: string[];
  logs: string[];
};

export const getScoutState = () => invoke<ScoutState>("scout_get_state");
export const saveScoutSettings = (settings: ScoutSettings) =>
  invoke<ScoutSettings>("scout_save_settings", { settings });
export const saveScoutCampaign = (campaign: ScoutCampaign) =>
  invoke<ScoutState>("scout_save_campaign", { campaign });
export const deleteScoutCampaign = (campaignId: string) =>
  invoke<ScoutState>("scout_delete_campaign", { campaignId });
export const clearScoutCandidates = (campaignId?: string | null) =>
  invoke<ScoutState>("scout_clear_candidates", { campaignId: campaignId || null });
export const cancelScoutRun = (campaignId?: string | null) =>
  invoke<void>("scout_cancel_run", { campaignId: campaignId || null });
export const setScoutBrowserVisibility = (profileId: string, visible: boolean) =>
  invoke<string>("scout_set_browser_visibility", { profileId, visible });
export const checkHvideoStatus = () => invoke<ScoutHvideoHealth>("scout_check_hvideo");
export const runScoutCampaign = (campaignId: string, dryRun = false) =>
  invoke<ScoutState>("scout_run_campaign", { campaignId, dryRun });
export const suggestScoutStrategy = (campaign: ScoutCampaign) =>
  invoke<ScoutStrategySuggestion>("scout_suggest_strategy", { campaign });
export const pushScoutCandidates = (
  campaignId: string,
  candidateIds: string[],
  force = false,
) => invoke<ScoutPushResult>("scout_push_candidates", { campaignId, candidateIds, force });
export const syncScoutPipeline = (scheduleSlots: string[], triggerPublish?: boolean) =>
  invoke<ScoutSyncResult>("scout_sync_pipeline", {
    scheduleSlots,
    triggerPublish: triggerPublish ?? null,
  });

export const listHvideoJobs = () => invoke<HvideoJobsSnapshot>("hvideo_list_jobs");
export const controlHvideoJob = (projectId: number, action: HvideoControlAction) =>
  invoke<HvideoControlResult>("hvideo_control_job", { projectId, action });
export const shutdownHvideoServer = () => invoke<HvideoShutdownResult>("hvideo_shutdown_server");

export const onScoutEvent = (cb: (payload: ScoutEventPayload) => void): Promise<UnlistenFn> =>
  listen<ScoutEventPayload>("scout:event", (e) => cb(e.payload));
