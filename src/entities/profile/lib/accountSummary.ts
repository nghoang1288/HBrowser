import { stampMs } from "../../../shared/lib/utils";
import { aggregateAccountStats, type AccountStatsAggregate } from "./accountStats";
import type {
  ProfileAccountInfo,
  ProfileChannelPlatform,
  ProfileChannelStat,
  ProfileChannelStatus,
} from "../model/types";

export { aggregateAccountStats, type AccountStatsAggregate };

export type PlatformMeta = {
  id: ProfileChannelPlatform;
  label: string;
  short: string;
  badgeClass: string;
};

export const PLATFORM_LIST: readonly PlatformMeta[] = [
  { id: "facebook", label: "Facebook / Fanpage", short: "FB", badgeClass: "bg-blue-500/12 text-blue-600 dark:text-blue-400 border-blue-500/25" },
  { id: "tiktok", label: "TikTok", short: "TT", badgeClass: "bg-pink-500/12 text-pink-600 dark:text-pink-400 border-pink-500/25" },
  { id: "youtube", label: "YouTube", short: "YT", badgeClass: "bg-red-500/12 text-red-600 dark:text-red-400 border-red-500/25" },
  { id: "instagram", label: "Instagram", short: "IG", badgeClass: "bg-purple-500/12 text-purple-600 dark:text-purple-400 border-purple-500/25" },
  { id: "threads", label: "Threads", short: "TH", badgeClass: "bg-zinc-500/12 text-zinc-700 dark:text-zinc-300 border-zinc-500/25" },
  { id: "x", label: "X / Twitter", short: "X", badgeClass: "bg-slate-500/12 text-slate-700 dark:text-slate-300 border-slate-500/25" },
  { id: "other", label: "Khác", short: "KH", badgeClass: "bg-amber-500/12 text-amber-700 dark:text-amber-300 border-amber-500/25" },
];

export const PLATFORM_META: Record<string, PlatformMeta> = Object.fromEntries(
  PLATFORM_LIST.map((item) => [item.id, item]),
);

export function getPlatformMeta(platform: string): PlatformMeta {
  return PLATFORM_META[platform] ?? {
    id: "other",
    label: platform || "Khác",
    short: (platform || "KH").slice(0, 2).toUpperCase(),
    badgeClass: PLATFORM_META.other.badgeClass,
  };
}

export const CHANNEL_STATUS_OPTIONS: { id: ProfileChannelStatus; label: string; pillClass: string }[] = [
  { id: "active", label: "Hoạt động", pillClass: "bg-emerald-500/12 text-emerald-700 dark:text-emerald-400" },
  { id: "monetized", label: "Đã BKT", pillClass: "bg-amber-500/15 text-amber-700 dark:text-amber-300" },
  { id: "warming", label: "Đang nuôi", pillClass: "bg-sky-500/12 text-sky-700 dark:text-sky-400" },
  { id: "restricted", label: "Hạn chế", pillClass: "bg-rose-500/12 text-rose-700 dark:text-rose-400" },
];

export function getChannelStatusMeta(status: string) {
  return CHANNEL_STATUS_OPTIONS.find((s) => s.id === status) ?? null;
}

export function emptyChannelStat(platform: ProfileChannelPlatform = "facebook"): ProfileChannelStat {
  return {
    platform,
    name: "",
    handle: "",
    url: "",
    external_id: "",
    status: "active",
    followers: null,
    views: null,
    comments: null,
    posts: null,
    note: "",
  };
}

export function emptyAccountInfo(): ProfileAccountInfo {
  return {
    email: "",
    email_note: "",
    facebook_account: "",
    facebook_url: "",
    channels: [],
    long_note: "",
    stats_updated_at: null,
    history: [],
  };
}

export function cloneAccountInfo(info?: ProfileAccountInfo | null): ProfileAccountInfo {
  if (!info) return emptyAccountInfo();
  return {
    email: info.email ?? "",
    email_note: info.email_note ?? "",
    facebook_account: info.facebook_account ?? "",
    facebook_url: info.facebook_url ?? "",
    channels: (info.channels ?? []).map((c) => ({
      platform: c.platform ?? "facebook",
      name: c.name ?? "",
      handle: c.handle ?? "",
      url: c.url ?? "",
      external_id: c.external_id ?? "",
      status: c.status ?? "",
      followers: c.followers ?? null,
      views: c.views ?? null,
      comments: c.comments ?? null,
      posts: c.posts ?? null,
      note: c.note ?? "",
    })),
    long_note: info.long_note ?? "",
    stats_updated_at: info.stats_updated_at ?? null,
    history: (info.history ?? []).map((h) => ({
      recorded_at: h.recorded_at,
      total_followers: h.total_followers ?? 0,
      total_views: h.total_views ?? 0,
      total_comments: h.total_comments ?? 0,
      total_posts: h.total_posts ?? 0,
      by_channel: h.by_channel ? h.by_channel.map((b) => ({ ...b })) : [],
    })),
  };
}

export function formatCompactNum(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "—";
  const abs = Math.abs(n);
  if (abs >= 1_000_000_000) return `${(n / 1_000_000_000).toFixed(1).replace(/\.0$/, "")}B`;
  if (abs >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
  if (abs >= 1_000) return `${(n / 1_000).toFixed(1).replace(/\.0$/, "")}K`;
  return n.toLocaleString("en-US");
}

export function formatSignedDelta(delta: number | null | undefined): string | null {
  if (delta === null || delta === undefined || delta === 0) return null;
  const sign = delta > 0 ? "+" : "-";
  return `${sign}${formatCompactNum(Math.abs(delta))}`;
}

export function formatDossierStamp(stamp: string | null | undefined): string {
  const ms = stampMs(stamp);
  if (ms === null) return "Chưa cập nhật";
  return new Date(ms).toLocaleString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatSnapshotShortDate(stamp: string | null | undefined): string {
  const ms = stampMs(stamp);
  if (ms === null) return "—";
  return new Date(ms).toLocaleDateString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
  });
}

export function summarizeAccountInfo(info?: ProfileAccountInfo | null): string {
  if (!info) return "";
  const parts: string[] = [];
  if (info.email?.trim()) parts.push(info.email.trim());
  if (info.facebook_account?.trim()) parts.push(`FB: ${info.facebook_account.trim()}`);
  const agg = aggregateAccountStats(info);
  if (agg.channelCount > 0) parts.push(`${agg.channelCount} kênh`);
  if (agg.hasMetrics) {
    if (agg.totalFollowers > 0) parts.push(`${formatCompactNum(agg.totalFollowers)} flw`);
    else if (agg.totalViews > 0) parts.push(`${formatCompactNum(agg.totalViews)} view`);
    else if (agg.totalPosts > 0) parts.push(`${formatCompactNum(agg.totalPosts)} bài`);
  }
  if (parts.length === 0 && info.long_note?.trim()) {
    return info.long_note.trim().split(/\r?\n/)[0];
  }
  return parts.join(" · ");
}

export function accountSearchChunks(info?: ProfileAccountInfo | null): string[] {
  if (!info) return [];
  const out: string[] = [];
  if (info.email) out.push(info.email);
  if (info.email_note) out.push(info.email_note);
  if (info.facebook_account) out.push(info.facebook_account);
  if (info.facebook_url) out.push(info.facebook_url);
  if (info.long_note) out.push(info.long_note);
  for (const ch of info.channels ?? []) {
    if (ch.platform) out.push(ch.platform);
    if (ch.name) out.push(ch.name);
    if (ch.handle) out.push(ch.handle);
    if (ch.external_id) out.push(ch.external_id);
    if (ch.url) out.push(ch.url);
    if (ch.note) out.push(ch.note);
  }
  return out;
}
