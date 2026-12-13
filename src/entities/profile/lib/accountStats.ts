import type { ProfileAccountInfo, ProfileStatsSnapshot } from "../model/types.ts";

export type AccountStatsAggregate = {
  channelCount: number;
  totalFollowers: number;
  totalViews: number;
  totalComments: number;
  totalPosts: number;
  hasMetrics: boolean;
  deltaFollowers: number | null;
  deltaViews: number | null;
  deltaComments: number | null;
  deltaPosts: number | null;
  latestSnapshot: ProfileStatsSnapshot | null;
  previousSnapshot: ProfileStatsSnapshot | null;
};

export function aggregateAccountStats(
  info?: ProfileAccountInfo | null,
  platformFilter?: string | null,
): AccountStatsAggregate {
  const plat = platformFilter && platformFilter !== "all" ? platformFilter.trim().toLowerCase() : null;
  const allChannels = info?.channels ?? [];
  const channels = plat
    ? allChannels.filter((c) => (c.platform || "").toLowerCase() === plat)
    : allChannels;
  const hasMetrics = channels.some(
    (c) => c.followers != null || c.views != null || c.comments != null || c.posts != null,
  );
  const totalFollowers = channels.reduce((sum, c) => sum + (c.followers ?? 0), 0);
  const totalViews = channels.reduce((sum, c) => sum + (c.views ?? 0), 0);
  const totalComments = channels.reduce((sum, c) => sum + (c.comments ?? 0), 0);
  const totalPosts = channels.reduce((sum, c) => sum + (c.posts ?? 0), 0);
  const history = info?.history ?? [];
  const latestSnapshot = history.length > 0 ? history[history.length - 1] : null;
  const previousSnapshot = history.length >= 2 ? history[history.length - 2] : null;

  let deltaFollowers: number | null = null;
  let deltaViews: number | null = null;
  let deltaComments: number | null = null;
  let deltaPosts: number | null = null;
  if (latestSnapshot && previousSnapshot) {
    if (!plat) {
      deltaFollowers = totalFollowers - previousSnapshot.total_followers;
      deltaViews = totalViews - previousSnapshot.total_views;
      deltaComments = totalComments - (previousSnapshot.total_comments ?? 0);
      deltaPosts = totalPosts - previousSnapshot.total_posts;
    } else if (previousSnapshot.by_channel && previousSnapshot.by_channel.length > 0) {
      const prevForPlat = previousSnapshot.by_channel.filter(
        (b) => (b.platform || "").toLowerCase() === plat,
      );
      if (prevForPlat.length > 0) {
        const prevFollowers = prevForPlat.reduce((sum, b) => sum + (b.followers ?? 0), 0);
        const prevViews = prevForPlat.reduce((sum, b) => sum + (b.views ?? 0), 0);
        const prevComments = prevForPlat.reduce((sum, b) => sum + (b.comments ?? 0), 0);
        const prevPosts = prevForPlat.reduce((sum, b) => sum + (b.posts ?? 0), 0);
        deltaFollowers = totalFollowers - prevFollowers;
        deltaViews = totalViews - prevViews;
        deltaComments = totalComments - prevComments;
        deltaPosts = totalPosts - prevPosts;
      }
    }
  }
  return {
    channelCount: channels.length,
    totalFollowers,
    totalViews,
    totalComments,
    totalPosts,
    hasMetrics,
    deltaFollowers,
    deltaViews,
    deltaComments,
    deltaPosts,
    latestSnapshot,
    previousSnapshot,
  };
}
