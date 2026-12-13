// node --test: verifies platform-aware metric & delta aggregation in `aggregateAccountStats`.
import { test } from "node:test";
import assert from "node:assert/strict";
import { aggregateAccountStats } from "./accountStats.ts";
import type { ProfileAccountInfo } from "../model/types.ts";

const sampleInfo: ProfileAccountInfo = {
  email: "creator@example.com",
  email_note: "",
  facebook_account: "Creator FB",
  facebook_url: "",
  long_note: "",
  stats_updated_at: "2026-12-03T10:00:00Z",
  channels: [
    {
      platform: "facebook",
      name: "FB Page",
      handle: "@fbpage",
      url: "",
      external_id: "1",
      status: "active",
      followers: 1000,
      views: 50000,
      comments: 140,
      posts: 20,
      note: "",
    },
    {
      platform: "instagram",
      name: "IG Reels",
      handle: "@igreels",
      url: "",
      external_id: "2",
      status: "active",
      followers: 2500,
      views: 120000,
      comments: 310,
      posts: 35,
      note: "",
    },
    {
      platform: "tiktok",
      name: "TikTok US",
      handle: "@ttus",
      url: "",
      external_id: "3",
      status: "active",
      followers: 4000,
      views: 300000,
      comments: 650,
      posts: 40,
      note: "",
    },
  ],
  history: [
    {
      recorded_at: "2026-12-01T10:00:00Z",
      total_followers: 6500,
      total_views: 400000,
      total_comments: 900,
      total_posts: 85,
      by_channel: [
        { platform: "facebook", name: "FB Page", handle: "@fbpage", followers: 800, views: 40000, comments: 110, posts: 18 },
        { platform: "instagram", name: "IG Reels", handle: "@igreels", followers: 2200, views: 100000, comments: 260, posts: 30 },
        { platform: "tiktok", name: "TikTok US", handle: "@ttus", followers: 3500, views: 260000, comments: 530, posts: 37 },
      ],
    },
    {
      recorded_at: "2026-12-03T10:00:00Z",
      total_followers: 7500,
      total_views: 470000,
      total_comments: 1100,
      total_posts: 95,
      by_channel: [
        { platform: "facebook", name: "FB Page", handle: "@fbpage", followers: 1000, views: 50000, comments: 140, posts: 20 },
        { platform: "instagram", name: "IG Reels", handle: "@igreels", followers: 2500, views: 120000, comments: 310, posts: 35 },
        { platform: "tiktok", name: "TikTok US", handle: "@ttus", followers: 4000, views: 300000, comments: 650, posts: 40 },
      ],
    },
  ],
};

test("aggregateAccountStats returns full totals when filter is omitted or 'all'", () => {
  const all = aggregateAccountStats(sampleInfo);
  assert.equal(all.channelCount, 3);
  assert.equal(all.totalFollowers, 7500);
  assert.equal(all.totalViews, 470000);
  assert.equal(all.totalComments, 1100);
  assert.equal(all.totalPosts, 95);
  assert.equal(all.hasMetrics, true);
  assert.equal(all.deltaFollowers, 1000);
  assert.equal(all.deltaViews, 70000);
  assert.equal(all.deltaComments, 200);
  assert.equal(all.deltaPosts, 10);

  const explicitAll = aggregateAccountStats(sampleInfo, "all");
  assert.equal(explicitAll.totalViews, 470000);
  assert.equal(explicitAll.totalComments, 1100);
});

test("aggregateAccountStats filters metrics and by_channel deltas per platform", () => {
  const fb = aggregateAccountStats(sampleInfo, "facebook");
  assert.equal(fb.channelCount, 1);
  assert.equal(fb.totalFollowers, 1000);
  assert.equal(fb.totalViews, 50000);
  assert.equal(fb.totalComments, 140);
  assert.equal(fb.totalPosts, 20);
  assert.equal(fb.hasMetrics, true);
  assert.equal(fb.deltaFollowers, 200);
  assert.equal(fb.deltaViews, 10000);
  assert.equal(fb.deltaComments, 30);
  assert.equal(fb.deltaPosts, 2);

  const ig = aggregateAccountStats(sampleInfo, "instagram");
  assert.equal(ig.channelCount, 1);
  assert.equal(ig.totalFollowers, 2500);
  assert.equal(ig.totalViews, 120000);
  assert.equal(ig.totalComments, 310);
  assert.equal(ig.deltaViews, 20000);
  assert.equal(ig.deltaComments, 50);
});

test("aggregateAccountStats returns zeroed stats when no channel matches platform", () => {
  const yt = aggregateAccountStats(sampleInfo, "youtube");
  assert.equal(yt.channelCount, 0);
  assert.equal(yt.totalFollowers, 0);
  assert.equal(yt.totalViews, 0);
  assert.equal(yt.totalComments, 0);
  assert.equal(yt.totalPosts, 0);
  assert.equal(yt.hasMetrics, false);
  assert.equal(yt.deltaViews, null);
  assert.equal(yt.deltaComments, null);
});
