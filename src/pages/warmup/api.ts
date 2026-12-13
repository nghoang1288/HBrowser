import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

export type WarmupPlatformId = "facebook" | "instagram" | "tiktok" | "threads";
export type WarmupBrowseMode = "mixed" | "feed_only" | "search_seed";
export type WarmupLlmProvider = "bonsai_local" | "ollama" | "openai_compat" | "hvideo_shared";
export type WarmupDecisionMode = "hybrid" | "llm_all" | "rules_only";

export const ALL_WARMUP_PLATFORMS: { id: WarmupPlatformId; label: string; short: string }[] = [
  { id: "facebook", label: "Facebook", short: "FB" },
  { id: "instagram", label: "Instagram", short: "IG" },
  { id: "tiktok", label: "TikTok", short: "TT" },
  { id: "threads", label: "Threads", short: "TH" },
];

export type WarmupLlmSettings = {
  enabled: boolean;
  provider: WarmupLlmProvider | string;
  base_url: string;
  model: string;
  api_key: string;
  timeout_sec: number;
  decision_mode: WarmupDecisionMode | string;
};

export type WarmupSettings = {
  max_concurrent_per_ip: number;
  max_concurrent_total: number;
  background_minimized: boolean;
  auto_close_browser: boolean;
  auto_stop_bonsai_on_idle: boolean;
  auto_sync_channels_after_warmup?: boolean;
  auto_schedule_enabled: boolean;
  quiet_hours_start: number;
  quiet_hours_end: number;
  disabled_skills: string[];
  llm: WarmupLlmSettings;
};

export type PlatformDayStat = {
  viewed: number;
  watched_videos: number;
  matched: number;
  liked: number;
  skipped_ads: number;
};

export type WarmupPlan = {
  id: string;
  name: string;
  profile_id: string;
  niche_preset_id: string;
  enabled: boolean;
  platforms: WarmupPlatformId[];
  browse_mode: WarmupBrowseMode | string;
  include_keywords: string[];
  exclude_keywords: string[];
  seed_queries: string[];
  niche_description: string;
  min_duration_min: number;
  max_duration_min: number;
  min_watch_sec: number;
  max_watch_sec: number;
  max_likes_per_platform: number;
  daily_like_cap_per_platform: number;
  like_probability: number;
  min_relevance_score: number;
  interval_hours: number;
  auto_learn_keywords: boolean;
  max_new_keywords_per_run: number;
  suggested_keywords: string[];
  last_run_ms: number;
  last_status: string;
  last_message: string;
  stats_date: string;
  daily_stats: Record<string, PlatformDayStat>;
};

export type WarmupRunRecord = {
  id: string;
  plan_id: string;
  plan_name: string;
  profile_id: string;
  started_at_ms: number;
  finished_at_ms: number;
  dry_run: boolean;
  status: string;
  viewed: number;
  watched_videos: number;
  matched: number;
  liked: number;
  llm_calls: number;
  message: string;
};

export type WarmupIdeaStatus = "new" | "queued_hvideo" | "dismissed";

export type WarmupIdea = {
  id: string;
  plan_id: string;
  profile_id: string;
  platform: string;
  author: string;
  source_url: string;
  original_text: string;
  score: number;
  hook: string;
  angle: string;
  new_keywords: string[];
  is_video: boolean;
  video_duration_sec: number;
  discovered_at_ms: number;
  status: WarmupIdeaStatus | string;
  hvideo_project_id: number | null;
};

export type WarmupState = {
  settings: WarmupSettings;
  plans: WarmupPlan[];
  recent_runs: WarmupRunRecord[];
  ideas: WarmupIdea[];
};

export type IpBucketUsage = {
  bucket_key: string;
  label: string;
  running: number;
  limit: number;
};

export type WarmupConcurrencySnapshot = {
  active_total: number;
  max_total: number;
  max_per_ip: number;
  active_plan_ids: string[];
  buckets: IpBucketUsage[];
};

export type WarmupSkillManifest = {
  id: string;
  name: string;
  version: string;
  platform: string;
  description: string;
  capabilities: string[];
  author: string;
  source: "builtin" | "custom" | string;
  path: string;
  enabled: boolean;
};

export type WarmupLlmTestResult = {
  ok: boolean;
  provider: string;
  base_url: string;
  model: string;
  available_models: string[];
  latency_ms: number;
  message: string;
};

export type WarmupAutofillResult = {
  niche_description: string;
  include_keywords: string[];
  exclude_keywords: string[];
  seed_queries: string[];
  source: string;
};

export type WarmupEventPayload = {
  kind: string;
  plan_id: string;
  profile_id: string;
  platform: string;
  action: string;
  score: number | null;
  viewed: number | null;
  watched_videos: number | null;
  matched: number | null;
  liked: number | null;
  message: string;
  screenshot: string;
};

export const getWarmupState = () => invoke<WarmupState>("warmup_get_state");
export const getWarmupConcurrency = () =>
  invoke<WarmupConcurrencySnapshot>("warmup_get_concurrency");
export const saveWarmupSettings = (settings: WarmupSettings) =>
  invoke<WarmupSettings>("warmup_save_settings", { settings });
export const saveWarmupPlan = (plan: WarmupPlan) =>
  invoke<WarmupState>("warmup_save_plan", { plan });
export const deleteWarmupPlan = (planId: string) =>
  invoke<WarmupState>("warmup_delete_plan", { planId });
export const openWarmupSkillsDir = () => invoke<string>("warmup_open_skills_dir");
export const listWarmupSkills = () => invoke<WarmupSkillManifest[]>("warmup_list_skills");
export const testWarmupLlm = (llm: WarmupLlmSettings) =>
  invoke<WarmupLlmTestResult>("warmup_test_llm", { llm });
export const stopWarmupLocalLlm = () =>
  invoke<{ stopped: boolean; pid: number | null; message: string }>("warmup_stop_local_llm");
export const autofillWarmupNiche = (
  profileId: string,
  nichePresetId?: string,
  nicheName?: string,
) =>
  invoke<WarmupAutofillResult>("warmup_autofill_niche", {
    profileId,
    nichePresetId: nichePresetId || null,
    nicheName: nicheName || null,
  });
export const runWarmupPlan = (planId: string, dryRun = false, showWindow?: boolean) =>
  invoke<WarmupState>("warmup_run_plan", {
    planId,
    dryRun,
    showWindow: showWindow ?? null,
  });
export const cancelWarmupRun = (planId?: string | null) =>
  invoke<void>("warmup_cancel_run", { planId: planId || null });
export const applyWarmupSuggestedKeyword = (
  planId: string,
  keyword: string,
  target: "seed" | "include" | "dismiss",
) =>
  invoke<WarmupState>("warmup_apply_suggested_keyword", {
    planId,
    keyword,
    target,
  });
export const updateWarmupIdeaStatus = (
  ideaId: string,
  status: WarmupIdeaStatus,
) =>
  invoke<WarmupState>("warmup_update_idea_status", {
    ideaId,
    status,
  });
export const deleteWarmupIdea = (ideaId: string) =>
  invoke<WarmupState>("warmup_delete_idea", { ideaId });
export const pushWarmupIdeaToHvideo = (ideaId: string) =>
  invoke<{
    ok: boolean;
    project_id: number | null;
    deduplicated: boolean;
    message: string;
    state: WarmupState;
  }>("warmup_push_idea_hvideo", { ideaId });
export const setWarmupBrowserVisibility = (profileId: string, visible: boolean) =>
  invoke<string>("scout_set_browser_visibility", { profileId, visible });
export const onWarmupEvent = (
  cb: (payload: WarmupEventPayload) => void,
): Promise<UnlistenFn> => listen<WarmupEventPayload>("warmup:event", (e) => cb(e.payload));

export type ChannelSyncResult = {
  profile_id: string;
  profile_name: string;
  ok: boolean;
  updated_count: number;
  message: string;
  blocked: string[];
};

export type ChannelSyncProgressEvent = {
  profile_id: string;
  profile_name: string;
  index: number;
  total: number;
  status: string;
  message: string;
};

export const channelSyncProfile = (profileId: string) =>
  invoke<ChannelSyncResult>("channel_sync_profile", { profileId });

export const channelSyncAll = (profileIds?: string[]) =>
  invoke<ChannelSyncResult[]>("channel_sync_all", {
    profileIds: profileIds ?? null,
  });

export const onChannelSyncProgress = (
  cb: (payload: ChannelSyncProgressEvent) => void,
): Promise<UnlistenFn> =>
  listen<ChannelSyncProgressEvent>("channel-sync-progress", (e) => cb(e.payload));
