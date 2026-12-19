import { useCallback, useEffect, useMemo, useState } from "react";
import { create } from "zustand";
import { openUrl } from "@tauri-apps/plugin-opener";
import {
  Badge,
  Button,
  Card,
  CopyButton,
  EmptyState,
  IconButton,
  Input,
  SegmentControl,
  Select,
  Textarea,
  Tooltip,
  cn,
} from "@proxyshard/shardx-ui-kit";
import { PageBody, PageHeader } from "../../widgets/PageHeader";
import {
  CHANNEL_STATUS_OPTIONS,
  PLATFORM_LIST,
  accountSearchChunks,
  aggregateAccountStats,
  cloneAccountInfo,
  emptyChannelStat,
  formatCompactNum,
  formatDossierStamp,
  formatSignedDelta,
  getChannelStatusMeta,
  getPlatformMeta,
  isProtected,
  may,
  useProfile,
  type ProfileAccountInfo,
  type ProfileChannelPlatform,
  type ProfileMeta,
} from "../../entities/profile";
import { ACCENT_HEX, LABEL_COLORS } from "../../shared/constants";
import { useNav } from "../../shared/model/navigation";
import { useUnsaved } from "../../shared/model/unsaved";
import { toast } from "../../shared/model/toast";
import { useT } from "../../shared/i18n";
import {
  AddIcon,
  BackIcon,
  ClockIcon,
  DeleteIcon,
  ChevronRightIcon,
  ExternalLinkIcon,
  IdCardIcon,
  PlayIcon,
  RefreshIcon,
  SaveIcon,
  StopIcon,
} from "../../shared/icons";
import { clip } from "../../shared/lib/clipboard";
import {
  channelSyncAll,
  channelSyncProfile,
  onChannelSyncProgress,
} from "../warmup/api";
import { TrendChart } from "./TrendChart";

function dotColorOf(name: string, color: string | null): string {
  if (color) return color;
  let h = 0;
  for (const ch of name) h = (h * 31 + ch.codePointAt(0)!) >>> 0;
  return ACCENT_HEX[LABEL_COLORS[h % LABEL_COLORS.length].id];
}

type DetailTab = "accounts" | "metrics" | "notes";

type ChannelSyncStoreState = {
  syncingIds: Record<string, boolean>;
  syncingAll: boolean;
  doneCount: number;
  totalCount: number;
  setSyncing: (id: string, active: boolean) => void;
  setBatchState: (syncingAll: boolean, doneCount?: number, totalCount?: number) => void;
};

const useChannelSyncStore = create<ChannelSyncStoreState>((set) => ({
  syncingIds: {},
  syncingAll: false,
  doneCount: 0,
  totalCount: 0,
  setSyncing: (id, active) =>
    set((s) => {
      if (active) {
        if (s.syncingIds[id]) return s;
        return { syncingIds: { ...s.syncingIds, [id]: true } };
      }
      if (!s.syncingIds[id]) return s;
      const next = { ...s.syncingIds };
      delete next[id];
      return { syncingIds: next };
    }),
  setBatchState: (syncingAll, doneCount = 0, totalCount = 0) =>
    set({ syncingAll, doneCount, totalCount }),
}));

function safeUrl(raw: string): string | null {
  const s = raw.trim();
  if (!s) return null;
  if (/^https?:\/\//i.test(s)) return s;
  return `https://${s}`;
}

function parseOptionalCount(raw: string): number | null {
  const cleaned = raw.replace(/[,_\s]/g, "").trim();
  if (!cleaned) return null;
  const n = Number(cleaned);
  return Number.isFinite(n) && n >= 0 ? Math.floor(n) : null;
}

function normalizeForSave(info: ProfileAccountInfo): ProfileAccountInfo {
  return {
    ...info,
    email: info.email.trim(),
    email_note: info.email_note.trim(),
    facebook_account: info.facebook_account.trim(),
    facebook_url: info.facebook_url.trim(),
    long_note: info.long_note,
    channels: info.channels
      .filter(
        (c) =>
          c.name.trim() ||
          c.handle.trim() ||
          c.url.trim() ||
          c.external_id.trim() ||
          c.note.trim() ||
          c.followers !== null ||
          c.views !== null ||
          (c.comments ?? null) !== null ||
          c.posts !== null,
      )
      .map((c) => ({
        ...c,
        name: c.name.trim(),
        handle: c.handle.trim(),
        url: c.url.trim(),
        external_id: c.external_id.trim(),
        note: c.note.trim(),
      })),
  };
}

export function ChannelsPage() {
  const channelProfileId = useNav((s) => s.channelProfileId);
  const profiles = useProfile((s) => s.profiles);

  if (!channelProfileId) {
    return <ChannelsOverview profiles={profiles} />;
  }
  const selected = profiles.find((p) => p.id === channelProfileId);
  return <ChannelDetail profileId={channelProfileId} profile={selected} profiles={profiles} />;
}

function ChannelsOverview({ profiles }: { profiles: ProfileMeta[] }) {
  const t = useT();
  const openChannelProfile = useNav((s) => s.openChannelProfile);
  const running = useProfile((s) => s.running);
  const startStop = useProfile((s) => s.startStop);
  const [search, setSearch] = useState("");
  const [platformFilter, setPlatformFilter] = useState<string>("all");
  const syncingIds = useChannelSyncStore((s) => s.syncingIds);
  const syncingAll = useChannelSyncStore((s) => s.syncingAll);
  const doneCount = useChannelSyncStore((s) => s.doneCount);
  const totalCount = useChannelSyncStore((s) => s.totalCount);
  const setSyncing = useChannelSyncStore((s) => s.setSyncing);
  const setBatchState = useChannelSyncStore((s) => s.setBatchState);

  useEffect(() => {
    let unlisten: (() => void) | null = null;
    void onChannelSyncProgress((ev) => {
      if (ev.status === "syncing") {
        setSyncing(ev.profile_id, true);
      } else if (ev.status === "done" || ev.status === "error") {
        setSyncing(ev.profile_id, false);
        setBatchState(true, ev.index, ev.total);
      }
    }).then((fn) => {
      unlisten = fn;
    });
    return () => {
      if (unlisten) unlisten();
    };
  }, [setSyncing, setBatchState]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return profiles.filter((p) => {
      const channels = p.account_info?.channels ?? [];
      if (
        platformFilter !== "all" &&
        !channels.some((c) => (c.platform || "").toLowerCase() === platformFilter)
      ) {
        return false;
      }
      if (!q) return true;
      const hay = [
        p.name,
        p.notes ?? "",
        ...accountSearchChunks(p.account_info),
      ]
        .join("\n")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [profiles, search, platformFilter]);

  const totals = useMemo(() => {
    let configured = 0;
    let totalChannels = 0;
    let totalFollowers = 0;
    let totalViews = 0;
    let totalComments = 0;
    let totalPosts = 0;
    let deltaFollowers = 0;
    let hasFollowerDelta = false;
    let deltaViews = 0;
    let hasViewDelta = false;
    let deltaComments = 0;
    let hasCommentDelta = false;

    for (const p of filtered) {
      if (p.protected) continue;
      const info = p.account_info;
      if (
        info &&
        (info.email?.trim() ||
          info.facebook_account?.trim() ||
          info.long_note?.trim() ||
          info.channels.length > 0)
      ) {
        configured += 1;
      }
      const agg = aggregateAccountStats(info, platformFilter);
      totalChannels += agg.channelCount;
      totalFollowers += agg.totalFollowers;
      totalViews += agg.totalViews;
      totalComments += agg.totalComments;
      totalPosts += agg.totalPosts;
      if (agg.deltaFollowers !== null) {
        deltaFollowers += agg.deltaFollowers;
        hasFollowerDelta = true;
      }
      if (agg.deltaViews !== null) {
        deltaViews += agg.deltaViews;
        hasViewDelta = true;
      }
      if (agg.deltaComments !== null) {
        deltaComments += agg.deltaComments;
        hasCommentDelta = true;
      }
    }
    return {
      configured,
      totalChannels,
      totalFollowers,
      totalViews,
      totalComments,
      totalPosts,
      deltaFollowers: hasFollowerDelta ? deltaFollowers : null,
      deltaViews: hasViewDelta ? deltaViews : null,
      deltaComments: hasCommentDelta ? deltaComments : null,
    };
  }, [filtered, platformFilter]);

  const activePlatformMeta = platformFilter !== "all" ? getPlatformMeta(platformFilter) : null;

  const copyText = async (text: string) => {
    await clip.write(text);
    toast.ok(t("kit.copied"));
  };

  const eligibleSyncIds = useMemo(
    () =>
      filtered
        .filter((p) => !isProtected(p) && (p.account_info?.channels?.length ?? 0) > 0)
        .map((p) => p.id),
    [filtered],
  );

  const handleSyncOne = async (p: ProfileMeta) => {
    if (syncingIds[p.id]) return;
    setSyncing(p.id, true);
    try {
      const res = await channelSyncProfile(p.id);
      if (res.updated_count > 0) {
        toast.ok(res.message);
      } else {
        toast.info(res.message);
      }
    } catch (e) {
      toast.fail({ title: `Đồng bộ “${p.name}” thất bại`, detail: e });
    } finally {
      setSyncing(p.id, false);
    }
  };

  const handleSyncAll = async () => {
    const toRun = eligibleSyncIds.filter((id) => !syncingIds[id]);
    if (syncingAll || toRun.length === 0) return;
    setBatchState(true, 0, toRun.length);
    try {
      const results = await channelSyncAll(toRun);
      const totalChannels = results.reduce((sum, r) => sum + (r.updated_count || 0), 0);
      const updatedProfiles = results.filter((r) => r.updated_count > 0).length;
      const blockedList = Array.from(new Set(results.flatMap((r) => r.blocked || [])));
      const baseMsg = `Đã đồng bộ ${updatedProfiles}/${results.length} profile (${totalChannels} kênh).`;
      if (blockedList.length > 0) {
        toast.info(`${baseMsg} Bị chặn / cần đăng nhập: ${blockedList.join(", ")}.`);
      } else {
        toast.ok(baseMsg);
      }
    } catch (e) {
      toast.fail({ title: "Đồng bộ tất cả thất bại", detail: e });
    } finally {
      setBatchState(false, 0, 0);
    }
  };

  const runnableSyncCount = eligibleSyncIds.filter((id) => !syncingIds[id]).length;

  return (
    <>
      <PageHeader
        title="Hồ sơ Kênh"
        count={filtered.length === profiles.length ? profiles.length : { shown: filtered.length, total: profiles.length }}
        help={{
          title: "Hồ sơ Kênh",
          body: "Tổng hợp email, tài khoản Facebook gốc, các kênh MXH, số liệu follower/view và lịch sử tăng trưởng của từng profile.",
        }}
        filter={{ value: search, onChange: setSearch, placeholder: "Tìm profile, email, FB, @handle, MBS ID..." }}
        actions={
          <Tooltip content="Mở ngầm song song các profile qua CDP để quét số liệu mới nhất và ghi mốc lịch sử">
            <Button
              variant="neutral"
              mode="stroke"
              size="xsmall"
              isLoading={syncingAll}
              disabled={syncingAll || runnableSyncCount === 0}
              leftIcon={<RefreshIcon className="size-3.5" />}
              onClick={() => void handleSyncAll()}
            >
              {syncingAll ? `Đang quét (${doneCount}/${totalCount})...` : "Đồng bộ tất cả"}
            </Button>
          </Tooltip>
        }
      />
      <PageBody>
        <div className="flex flex-col gap-4">
          {/* KPI strip */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <KpiCard
              label={activePlatformMeta ? `Profile có ${activePlatformMeta.label}` : "Profile đã gắn hồ sơ"}
              value={`${totals.configured}/${profiles.length}`}
              sub={activePlatformMeta ? `Đang lọc: ${activePlatformMeta.short}` : "Đang quản lý"}
            />
            <KpiCard
              label={activePlatformMeta ? `Kênh ${activePlatformMeta.label}` : "Tổng kênh MXH"}
              value={String(totals.totalChannels)}
              sub={activePlatformMeta ? activePlatformMeta.label : "FB / TT / YT / IG / TH"}
            />
            <KpiCard
              label="Tổng Followers / Subs"
              value={formatCompactNum(totals.totalFollowers)}
              delta={totals.deltaFollowers}
            />
            <KpiCard
              label="Tổng Views"
              value={formatCompactNum(totals.totalViews)}
              delta={totals.deltaViews}
            />
            <KpiCard
              label="Tổng Comments"
              value={formatCompactNum(totals.totalComments)}
              delta={totals.deltaComments}
            />
            <KpiCard
              label="Tổng Video / Bài"
              value={formatCompactNum(totals.totalPosts)}
              sub="Đã xuất bản"
            />
          </div>

          {/* Platform filter */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <SegmentControl
              fit
              size="xsmall"
              aria-label="Lọc theo nền tảng"
              value={platformFilter}
              onChange={setPlatformFilter}
              items={[
                { value: "all", label: "Tất cả" },
                { value: "facebook", label: "Facebook" },
                { value: "tiktok", label: "TikTok" },
                { value: "youtube", label: "YouTube" },
                { value: "instagram", label: "Instagram" },
                { value: "threads", label: "Threads" },
              ]}
            />
            <span className="text-help text-text-soft-400">
              Bấm Chi tiết ở từng dòng để chỉnh sửa tài khoản, số liệu & xem biểu đồ tăng trưởng.
            </span>
          </div>

          {filtered.length === 0 ? (
            <EmptyState
              icon={<IdCardIcon className="size-[24px]" />}
              title="Không tìm thấy profile phù hợp"
              hint="Thử đổi từ khóa tìm kiếm hoặc chọn bộ lọc nền tảng Tất cả."
              action={
                (search || platformFilter !== "all")
                  ? {
                      label: "Xóa bộ lọc",
                      onClick: () => {
                        setSearch("");
                        setPlatformFilter("all");
                      },
                    }
                  : undefined
              }
            />
          ) : (
            <Card variant="surface" padding="none" className="overflow-hidden">
              <div className="overflow-x-auto">
                <table className="w-full min-w-[860px] border-collapse text-left text-ui">
                  <thead>
                    <tr className="whitespace-nowrap border-b border-stroke-soft-200 bg-bg-weak-50 text-section-label text-text-soft-400">
                      <th className="px-3.5 py-2.5 font-medium">Profile</th>
                      <th className="px-3 py-2.5 font-medium">Email</th>
                      <th className="px-3 py-2.5 font-medium">Facebook</th>
                      <th className="px-3 py-2.5 font-medium">Kênh</th>
                      <th className="px-3 py-2.5 text-right font-medium">Followers</th>
                      <th className="px-3 py-2.5 text-right font-medium">Views</th>
                      <th className="px-3 py-2.5 text-right font-medium">Comments</th>
                      <th className="px-3 py-2.5 text-right font-medium">Video</th>
                      <th className="px-3 py-2.5 font-medium">Cập nhật</th>
                      <th className="px-3.5 py-2.5 text-right font-medium">Thao tác</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filtered.map((p) => {
                      const locked = isProtected(p);
                      const info = locked ? null : p.account_info;
                      const stats = aggregateAccountStats(info, platformFilter);
                      const visibleChannels = info
                        ? (platformFilter === "all"
                            ? info.channels
                            : info.channels.filter((c) => (c.platform || "").toLowerCase() === platformFilter))
                        : [];
                      const isRun = Boolean(running[p.id]);
                      const deltaFlw = formatSignedDelta(stats.deltaFollowers);
                      // A row with nothing to show gets one quiet line, not eight dashes.
                      const hasDossier = !!info && (
                        !!info.email.trim() || !!info.facebook_account.trim() || info.channels.length > 0 || stats.hasMetrics
                      );
                      return (
                        <tr
                          key={p.id}
                          className="border-b border-stroke-soft-200 last:border-b-0 hover:bg-bg-hover/60"
                        >
                          <td className="px-3.5 py-2.5 align-middle">
                            <div className="flex items-center gap-2">
                              <span
                                aria-hidden="true"
                                className="size-[10px] shrink-0 rounded-full"
                                style={{ backgroundColor: dotColorOf(p.name, p.color) }}
                              />
                              <div className="min-w-0">
                                <div className="flex items-center gap-1.5">
                                  <span className="truncate font-medium text-text-strong-950">{p.name}</span>
                                  {isRun && (
                                    <Badge color="success" size="small">
                                      Đang chạy
                                    </Badge>
                                  )}
                                  {locked && (
                                    <Badge color="gray" size="small">
                                      Đã khóa
                                    </Badge>
                                  )}
                                </div>
                                {p.folder && (
                                  <span className="text-help text-text-soft-400">{p.folder}</span>
                                )}
                              </div>
                            </div>
                          </td>
                          {!hasDossier ? (
                            <td colSpan={8} className="px-3 py-2.5 align-middle text-help text-text-soft-400">
                              {locked ? (
                                "Profile đã khóa: mở khóa để xem hồ sơ kênh."
                              ) : (
                                <span className="inline-flex items-center gap-2">
                                  <span>Chưa gắn hồ sơ kênh.</span>
                                  <Button mode="link" size="3xsmall" onClick={() => void openChannelProfile(p.id)}>
                                    Thêm hồ sơ
                                  </Button>
                                </span>
                              )}
                            </td>
                          ) : (
                          <>
                          <td className="px-3 py-2.5 align-middle">
                            {locked ? (
                              <span className="text-help text-text-soft-400">Đã khóa</span>
                            ) : info?.email ? (
                              <div className="flex items-center gap-1">
                                <span data-selectable className="max-w-[180px] truncate font-mono text-secondary text-text-strong-950">
                                  {info.email}
                                </span>
                                <CopyButton size="3xsmall" label="Copy email" onCopy={() => copyText(info.email)} />
                              </div>
                            ) : (
                              <span className="text-text-soft-400">—</span>
                            )}
                          </td>
                          <td className="px-3 py-2.5 align-middle">
                            {locked ? (
                              <span className="text-text-soft-400">—</span>
                            ) : info?.facebook_account ? (
                              <span data-selectable className="block max-w-[140px] truncate text-text-strong-950">
                                {info.facebook_account}
                              </span>
                            ) : (
                              <span className="text-text-soft-400">—</span>
                            )}
                          </td>
                          <td className="px-3 py-2.5 align-middle">
                            {locked || visibleChannels.length === 0 ? (
                              <span className="text-text-soft-400">—</span>
                            ) : (
                              <div className="flex flex-wrap items-center gap-1">
                                {visibleChannels.map((ch, idx) => {
                                  const pm = getPlatformMeta(ch.platform);
                                  const label = ch.handle || ch.name || ch.external_id || pm.label;
                                  return (
                                    <Tooltip
                                      key={idx}
                                      content={`${pm.label}: ${[ch.name, ch.handle, ch.external_id ? `ID: ${ch.external_id}` : ""].filter(Boolean).join(" · ")}`}
                                    >
                                      <span
                                        className={cn(
                                          "inline-flex max-w-[155px] items-center gap-1 rounded-chip-sm border px-1.5 py-0.5 text-micro",
                                          pm.badgeClass,
                                        )}
                                      >
                                        <span className="font-semibold">{pm.short}</span>
                                        <span className="truncate">{label}</span>
                                      </span>
                                    </Tooltip>
                                  );
                                })}
                              </div>
                            )}
                          </td>
                          <td className="px-3 py-2.5 text-right align-middle tabular-nums">
                            {stats.hasMetrics ? (
                              <div className="inline-flex items-center justify-end gap-1">
                                <span className="font-medium text-text-strong-950">
                                  {formatCompactNum(stats.totalFollowers)}
                                </span>
                                {deltaFlw && (
                                  <Badge color={stats.deltaFollowers! > 0 ? "success" : "error"} size="small">
                                    {deltaFlw}
                                  </Badge>
                                )}
                              </div>
                            ) : (
                              <span className="text-text-soft-400">—</span>
                            )}
                          </td>
                          <td className="px-3 py-2.5 text-right align-middle tabular-nums text-text-strong-950">
                            {stats.hasMetrics ? formatCompactNum(stats.totalViews) : <span className="text-text-soft-400">—</span>}
                          </td>
                          <td className="px-3 py-2.5 text-right align-middle tabular-nums text-text-strong-950">
                            {stats.hasMetrics ? formatCompactNum(stats.totalComments) : <span className="text-text-soft-400">—</span>}
                          </td>
                          <td className="px-3 py-2.5 text-right align-middle tabular-nums text-text-strong-950">
                            {stats.hasMetrics ? formatCompactNum(stats.totalPosts) : <span className="text-text-soft-400">—</span>}
                          </td>
                          <td className="px-3 py-2.5 align-middle text-help text-text-soft-400">
                            {info?.stats_updated_at ? formatDossierStamp(info.stats_updated_at) : "—"}
                          </td>
                          </>
                          )}
                          <td className="px-3.5 py-2.5 text-right align-middle">
                            <div className="inline-flex items-center gap-1">
                              <IconButton
                                size="2xsmall"
                                variant="neutral"
                                mode="ghost"
                                label="Đồng bộ số liệu kênh qua CDP"
                                disabled={
                                  locked ||
                                  (p.account_info?.channels?.length ?? 0) === 0 ||
                                  Boolean(syncingIds[p.id])
                                }
                                icon={
                                  <RefreshIcon
                                    className={cn("size-3.5", syncingIds[p.id] && "animate-spin")}
                                  />
                                }
                                onClick={() => void handleSyncOne(p)}
                              />
                              <IconButton
                                size="2xsmall"
                                variant="neutral"
                                mode="ghost"
                                label={isRun ? "Dừng profile" : "Chạy profile"}
                                icon={isRun ? <StopIcon className="size-3.5 text-error-base" /> : <PlayIcon className="size-3.5" />}
                                onClick={() => void startStop(p)}
                              />
                              <Button
                                variant="neutral"
                                mode="stroke"
                                size="3xsmall"
                                rightIcon={<ChevronRightIcon className="size-3" />}
                                onClick={() => void openChannelProfile(p.id)}
                              >
                                Chi tiết
                              </Button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </Card>
          )}
        </div>
      </PageBody>
    </>
  );
}

function ChannelDetail({
  profileId,
  profile,
  profiles,
}: {
  profileId: string;
  profile: ProfileMeta | undefined;
  profiles: ProfileMeta[];
}) {
  const t = useT();
  const openChannelProfile = useNav((s) => s.openChannelProfile);
  const running = useProfile((s) => s.running);
  const startStop = useProfile((s) => s.startStop);
  const setAccountInfo = useProfile((s) => s.setAccountInfo);
  const setNotes = useProfile((s) => s.setNotes);

  const [tab, setTab] = useState<DetailTab>("accounts");
  const [saving, setSaving] = useState(false);
  const syncing = useChannelSyncStore((s) => Boolean(s.syncingIds[profileId]));
  const setSyncing = useChannelSyncStore((s) => s.setSyncing);
  const [draft, setDraft] = useState<ProfileAccountInfo>(() => cloneAccountInfo(profile?.account_info));
  const [shortNote, setShortNote] = useState<string>(profile?.notes ?? "");

  // Reset local editor when switching profiles
  useEffect(() => {
    setDraft(cloneAccountInfo(profile?.account_info));
    setShortNote(profile?.notes ?? "");
  }, [profileId, profile?.account_info, profile?.notes]);

  const locked = profile ? isProtected(profile) : false;
  const canEdit = profile ? may(profile, "edit") && !locked : false;

  const dirty = useMemo(() => {
    if (!profile || !canEdit) return false;
    const baseAccount = normalizeForSave(cloneAccountInfo(profile.account_info));
    const currentAccount = normalizeForSave(draft);
    const shortChanged = shortNote !== (profile.notes ?? "");
    return shortChanged || JSON.stringify(baseAccount) !== JSON.stringify(currentAccount);
  }, [profile, canEdit, draft, shortNote]);

  const saveAll = useCallback(
    async (forceSnapshot: boolean): Promise<boolean> => {
      if (!profile || !canEdit) return false;
      setSaving(true);
      try {
        const cleaned = normalizeForSave(draft);
        const updated = await setAccountInfo(profile.id, cleaned, forceSnapshot);
        if (!updated) return false;
        if (shortNote !== (profile.notes ?? "")) {
          const notesOk = await setNotes(profile.id, shortNote);
          if (!notesOk) return false;
        }
        setDraft(cloneAccountInfo(updated.account_info));
        toast.saved(
          forceSnapshot
            ? `Đã lưu & ghi mốc số liệu mới cho “${profile.name}”`
            : `Đã lưu Hồ sơ Kênh “${profile.name}”`,
        );
        return true;
      } finally {
        setSaving(false);
      }
    },
    [profile, canEdit, draft, shortNote, setAccountInfo, setNotes],
  );

  useUnsaved(
    dirty && profile
      ? {
          id: `channels:${profile.id}`,
          label: `Hồ sơ Kênh · ${profile.name}`,
          save: () => saveAll(false),
          discard: () => {
            setDraft(cloneAccountInfo(profile.account_info));
            setShortNote(profile.notes ?? "");
          },
        }
      : null,
  );

  if (!profile) {
    return (
      <>
        <PageHeader title="Hồ sơ Kênh" />
        <PageBody>
          <EmptyState
            icon={<IdCardIcon className="size-[24px]" />}
            title="Không tìm thấy profile"
            hint="Profile này có thể đã bị xóa hoặc chuyển sang Trash."
            action={{
              label: "Quay lại danh sách",
              onClick: () => void openChannelProfile(null),
            }}
          />
        </PageBody>
      </>
    );
  }

  const isRun = Boolean(running[profile.id]);
  const stats = aggregateAccountStats(draft);

  const copyText = async (text: string) => {
    await clip.write(text);
    toast.ok(t("kit.copied"));
  };

  const openExternal = (raw: string) => {
    const url = safeUrl(raw);
    if (!url) return;
    void openUrl(url).catch(() => {});
  };

  const handleSyncDetail = async () => {
    if (!profile || locked || syncing || saving || draft.channels.length === 0) return;
    if (dirty && canEdit) {
      const savedOk = await saveAll(false);
      if (!savedOk) return;
    }
    setSyncing(profile.id, true);
    try {
      const res = await channelSyncProfile(profile.id);
      if (res.updated_count > 0) {
        toast.ok(res.message);
      } else {
        toast.info(res.message);
      }
    } catch (e) {
      toast.fail({ title: `Đồng bộ “${profile.name}” thất bại`, detail: e });
    } finally {
      setSyncing(profile.id, false);
    }
  };

  return (
    <>
      <PageHeader
        title={profile.name}
        lead={
          <div className="flex min-w-0 items-center gap-2">
            <Button
              variant="neutral"
              mode="ghost"
              size="xsmall"
              leftIcon={<BackIcon className="size-3.5" />}
              onClick={() => void openChannelProfile(null)}
            >
              Tất cả hồ sơ
            </Button>
            {/* The switcher beside it shows the name: the heading stays for
                screen readers and focus, without saying it twice on screen. */}
            <h1 data-page-title tabIndex={-1} className="sr-only">
              {profile.name}
            </h1>
          </div>
        }
        after={
          <div className="flex items-center gap-2">
            <span
              aria-hidden="true"
              className="size-[10px] shrink-0 rounded-full"
              style={{ backgroundColor: dotColorOf(profile.name, profile.color) }}
            />
            <div className="w-[220px]">
              <Select
                size="xsmall"
                aria-label="Chuyển nhanh profile"
                value={profile.id}
                options={profiles.map((p) => ({ value: p.id, label: p.name }))}
                onChange={(nextId) => {
                  if (nextId && nextId !== profile.id) void openChannelProfile(nextId);
                }}
              />
            </div>
            {isRun && <Badge color="success" size="small">Đang chạy</Badge>}
            {dirty && <Badge color="warning" size="small">Chưa lưu</Badge>}
          </div>
        }
        actions={
          <div className="flex items-center gap-1.5">
            <Button
              variant={isRun ? "error" : "neutral"}
              mode={isRun ? "lighter" : "stroke"}
              size="xsmall"
              leftIcon={isRun ? <StopIcon className="size-3.5" /> : <PlayIcon className="size-3.5" />}
              onClick={() => void startStop(profile)}
            >
              {isRun ? "Dừng" : "Chạy"}
            </Button>
            {!locked && (
              <Tooltip content="Mở ngầm profile qua CDP, quét số liệu mới nhất và cập nhật mốc biểu đồ">
                <Button
                  variant="neutral"
                  mode="stroke"
                  size="xsmall"
                  isLoading={syncing}
                  disabled={syncing || saving || draft.channels.length === 0}
                  leftIcon={<RefreshIcon className="size-3.5" />}
                  onClick={() => void handleSyncDetail()}
                >
                  Đồng bộ số liệu
                </Button>
              </Tooltip>
            )}
            {canEdit && (
              <>
                <Tooltip content="Lưu hồ sơ và tạo thêm 1 mốc lịch sử ngay cả khi đã có mốc trong ngày">
                  <Button
                    variant="neutral"
                    mode="stroke"
                    size="xsmall"
                    disabled={saving}
                    leftIcon={<ClockIcon className="size-3.5" />}
                    onClick={() => void saveAll(true)}
                  >
                    Lưu mốc ngay
                  </Button>
                </Tooltip>
                <Button
                  variant="primary"
                  size="xsmall"
                  isLoading={saving}
                  disabled={!dirty && !saving}
                  leftIcon={<SaveIcon className="size-3.5" />}
                  onClick={() => void saveAll(false)}
                >
                  Lưu thay đổi
                </Button>
              </>
            )}
          </div>
        }
      />

      <PageBody>
        {locked ? (
          <Card variant="surface" padding="md">
            <p className="m-0 text-ui text-text-sub-600">
              Profile này đang được khóa bằng mật khẩu. Mở khóa hoặc gỡ khóa profile để xem và chỉnh sửa Hồ sơ Kênh.
            </p>
          </Card>
        ) : (
          <div className="flex flex-col gap-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <SegmentControl
                fit
                semantics="tabs"
                size="small"
                aria-label="Mục Hồ sơ Kênh"
                value={tab}
                onChange={(v) => setTab(v as DetailTab)}
                items={[
                  { value: "accounts", label: "Tài khoản & Kênh", count: draft.channels.length },
                  { value: "metrics", label: "Số liệu & Lịch sử", count: draft.history.length },
                  { value: "notes", label: "Ghi chú vận hành" },
                ]}
              />
              {draft.stats_updated_at && (
                <span className="text-help text-text-soft-400">
                  Cập nhật số liệu gần nhất: {formatDossierStamp(draft.stats_updated_at)}
                </span>
              )}
            </div>

            {tab === "accounts" && (
              <div className="flex flex-col gap-4">
                <Card variant="surface" padding="md" className="flex flex-col gap-3">
                  <div className="flex items-center justify-between">
                    <h2 className="m-0 text-ui font-semibold text-text-strong-950">Tài khoản gốc gắn với profile</h2>
                  </div>
                  <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                    <div className="flex items-end gap-1.5">
                      <Input
                        label="Email chính"
                        wrapperClassName="min-w-0 flex-1"
                        technical
                        disabled={!canEdit}
                        placeholder="vd: account@gmail.com"
                        value={draft.email}
                        onChange={(e) => setDraft((d) => ({ ...d, email: e.target.value }))}
                      />
                      {draft.email && (
                        <CopyButton size="small" label="Copy email" onCopy={() => copyText(draft.email)} />
                      )}
                    </div>
                    <Input
                      label="Ghi chú Email / Mail khôi phục"
                      disabled={!canEdit}
                      placeholder="vd: mail khôi phục, lưu ý bảo mật..."
                      value={draft.email_note}
                      onChange={(e) => setDraft((d) => ({ ...d, email_note: e.target.value }))}
                    />
                    <div className="flex items-end gap-1.5">
                      <Input
                        label="Nick Facebook gốc"
                        wrapperClassName="min-w-0 flex-1"
                        disabled={!canEdit}
                        placeholder="vd: Trần Hg"
                        value={draft.facebook_account}
                        onChange={(e) => setDraft((d) => ({ ...d, facebook_account: e.target.value }))}
                      />
                      {draft.facebook_account && (
                        <CopyButton
                          size="small"
                          label="Copy tên Facebook"
                          onCopy={() => copyText(draft.facebook_account)}
                        />
                      )}
                    </div>
                    <div className="flex items-end gap-1.5">
                      <Input
                        label="Link Facebook cá nhân"
                        wrapperClassName="min-w-0 flex-1"
                        technical
                        disabled={!canEdit}
                        placeholder="https://facebook.com/..."
                        value={draft.facebook_url}
                        onChange={(e) => setDraft((d) => ({ ...d, facebook_url: e.target.value }))}
                      />
                      {draft.facebook_url && (
                        <IconButton
                          size="small"
                          variant="neutral"
                          mode="stroke"
                          label="Mở link Facebook"
                          icon={<ExternalLinkIcon className="size-3.5" />}
                          onClick={() => openExternal(draft.facebook_url)}
                        />
                      )}
                    </div>
                  </div>
                </Card>

                <Card variant="surface" padding="md" className="flex flex-col gap-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h2 className="m-0 text-ui font-semibold text-text-strong-950">
                        Danh sách kênh MXH ({draft.channels.length})
                      </h2>
                      <p className="m-0 text-help text-text-soft-400">
                        Theo dõi Fanpage, TikTok, YouTube, Instagram, Threads kèm số liệu hiện tại của từng kênh.
                      </p>
                    </div>
                    {canEdit && (
                      <Button
                        variant="neutral"
                        mode="stroke"
                        size="small"
                        leftIcon={<AddIcon className="size-3.5" />}
                        onClick={() =>
                          setDraft((d) => ({
                            ...d,
                            channels: [...d.channels, emptyChannelStat("facebook")],
                          }))
                        }
                      >
                        Thêm kênh
                      </Button>
                    )}
                  </div>

                  {draft.channels.length === 0 ? (
                    <div className="rounded-control border border-dashed border-stroke-soft-200 p-6 text-center text-secondary text-text-soft-400">
                      Chưa có kênh nào. Bấm <strong>Thêm kênh</strong> để bắt đầu theo dõi.
                    </div>
                  ) : (
                    <div className="flex flex-col gap-3">
                      {draft.channels.map((ch, idx) => {
                        const pm = getPlatformMeta(ch.platform);
                        return (
                          <div
                            key={idx}
                            className="flex flex-col gap-2.5 rounded-surface border border-stroke-soft-200 bg-bg-weak-50 p-3"
                          >
                            <div className="grid grid-cols-1 gap-2 md:grid-cols-[170px_minmax(0,1fr)_minmax(0,1fr)_140px_auto] md:items-end">
                              <Select
                                label="Nền tảng"
                                size="small"
                                disabled={!canEdit}
                                value={ch.platform}
                                options={PLATFORM_LIST.map((p) => ({ value: p.id, label: p.label }))}
                                onChange={(val) =>
                                  setDraft((d) => ({
                                    ...d,
                                    channels: d.channels.map((item, i) =>
                                      i === idx ? { ...item, platform: val as ProfileChannelPlatform } : item,
                                    ),
                                  }))
                                }
                              />
                              <Input
                                label="Tên kênh / Fanpage"
                                inputSize="small"
                                disabled={!canEdit}
                                placeholder={`vd: ${pm.short} Official`}
                                value={ch.name}
                                onChange={(e) =>
                                  setDraft((d) => ({
                                    ...d,
                                    channels: d.channels.map((item, i) =>
                                      i === idx ? { ...item, name: e.target.value } : item,
                                    ),
                                  }))
                                }
                              />
                              <Input
                                label="@handle / Page ID"
                                inputSize="small"
                                technical
                                disabled={!canEdit}
                                placeholder="@phimaimoinhat"
                                value={ch.handle}
                                onChange={(e) =>
                                  setDraft((d) => ({
                                    ...d,
                                    channels: d.channels.map((item, i) =>
                                      i === idx ? { ...item, handle: e.target.value } : item,
                                    ),
                                  }))
                                }
                              />
                              <Select
                                label="Trạng thái"
                                size="small"
                                disabled={!canEdit}
                                value={ch.status}
                                placeholder="Chọn"
                                options={CHANNEL_STATUS_OPTIONS.map((s) => ({ value: s.id, label: s.label }))}
                                onChange={(val) =>
                                  setDraft((d) => ({
                                    ...d,
                                    channels: d.channels.map((item, i) =>
                                      i === idx ? { ...item, status: val } : item,
                                    ),
                                  }))
                                }
                              />
                              {canEdit && (
                                <IconButton
                                  size="small"
                                  variant="neutral"
                                  mode="stroke"
                                  label="Xóa kênh này"
                                  icon={<DeleteIcon className="size-3.5 text-error-base" />}
                                  onClick={() =>
                                    setDraft((d) => ({
                                      ...d,
                                      channels: d.channels.filter((_, i) => i !== idx),
                                    }))
                                  }
                                />
                              )}
                            </div>

                            <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                              <div className="flex items-end gap-1.5">
                                <Input
                                  label="Link kênh"
                                  inputSize="small"
                                  technical
                                  wrapperClassName="min-w-0 flex-1"
                                  disabled={!canEdit}
                                  placeholder="https://..."
                                  value={ch.url}
                                  onChange={(e) =>
                                    setDraft((d) => ({
                                      ...d,
                                      channels: d.channels.map((item, i) =>
                                        i === idx ? { ...item, url: e.target.value } : item,
                                      ),
                                    }))
                                  }
                                />
                                {ch.url && (
                                  <IconButton
                                    size="small"
                                    variant="neutral"
                                    mode="stroke"
                                    label="Mở link kênh"
                                    icon={<ExternalLinkIcon className="size-3.5" />}
                                    onClick={() => openExternal(ch.url)}
                                  />
                                )}
                              </div>
                              <div className="flex items-end gap-1.5">
                                <Input
                                  label="ID nền tảng (MBS asset_id / UC...)"
                                  inputSize="small"
                                  technical
                                  wrapperClassName="min-w-0 flex-1"
                                  disabled={!canEdit}
                                  placeholder="vd: 1433609163172822 hoặc UCsdD..."
                                  value={ch.external_id}
                                  onChange={(e) =>
                                    setDraft((d) => ({
                                      ...d,
                                      channels: d.channels.map((item, i) =>
                                        i === idx ? { ...item, external_id: e.target.value } : item,
                                      ),
                                    }))
                                  }
                                />
                                {ch.external_id && (
                                  <CopyButton
                                    size="small"
                                    label="Copy ID nền tảng"
                                    onCopy={() => copyText(ch.external_id)}
                                  />
                                )}
                              </div>
                            </div>

                            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 md:grid-cols-[135px_135px_135px_135px_minmax(0,1fr)]">
                              <Input
                                label="Followers / Subs"
                                inputSize="small"
                                disabled={!canEdit}
                                placeholder="0"
                                value={ch.followers === null ? "" : String(ch.followers)}
                                onChange={(e) =>
                                  setDraft((d) => ({
                                    ...d,
                                    channels: d.channels.map((item, i) =>
                                      i === idx ? { ...item, followers: parseOptionalCount(e.target.value) } : item,
                                    ),
                                  }))
                                }
                              />
                              <Input
                                label="Views"
                                inputSize="small"
                                disabled={!canEdit}
                                placeholder="0"
                                value={ch.views === null ? "" : String(ch.views)}
                                onChange={(e) =>
                                  setDraft((d) => ({
                                    ...d,
                                    channels: d.channels.map((item, i) =>
                                      i === idx ? { ...item, views: parseOptionalCount(e.target.value) } : item,
                                    ),
                                  }))
                                }
                              />
                              <Input
                                label="Comments"
                                inputSize="small"
                                disabled={!canEdit}
                                placeholder="0"
                                value={(ch.comments ?? null) === null ? "" : String(ch.comments)}
                                onChange={(e) =>
                                  setDraft((d) => ({
                                    ...d,
                                    channels: d.channels.map((item, i) =>
                                      i === idx ? { ...item, comments: parseOptionalCount(e.target.value) } : item,
                                    ),
                                  }))
                                }
                              />
                              <Input
                                label="Số video / bài"
                                inputSize="small"
                                disabled={!canEdit}
                                placeholder="0"
                                value={ch.posts === null ? "" : String(ch.posts)}
                                onChange={(e) =>
                                  setDraft((d) => ({
                                    ...d,
                                    channels: d.channels.map((item, i) =>
                                      i === idx ? { ...item, posts: parseOptionalCount(e.target.value) } : item,
                                    ),
                                  }))
                                }
                              />
                              <Input
                                label="Ghi chú kênh"
                                inputSize="small"
                                disabled={!canEdit}
                                placeholder="Lưu ý riêng cho kênh này..."
                                value={ch.note}
                                onChange={(e) =>
                                  setDraft((d) => ({
                                    ...d,
                                    channels: d.channels.map((item, i) =>
                                      i === idx ? { ...item, note: e.target.value } : item,
                                    ),
                                  }))
                                }
                              />
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </Card>
              </div>
            )}

            {tab === "metrics" && (
              <div className="flex flex-col gap-4">
                <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
                  <KpiCard
                    label="Tổng Followers / Subs"
                    value={formatCompactNum(stats.totalFollowers)}
                    delta={stats.deltaFollowers}
                  />
                  <KpiCard
                    label="Tổng Views"
                    value={formatCompactNum(stats.totalViews)}
                    delta={stats.deltaViews}
                  />
                  <KpiCard
                    label="Tổng Comments"
                    value={formatCompactNum(stats.totalComments)}
                    delta={stats.deltaComments}
                  />
                  <KpiCard
                    label="Tổng Video / Bài"
                    value={formatCompactNum(stats.totalPosts)}
                    delta={stats.deltaPosts}
                  />
                  <KpiCard
                    label="Số kênh & Mốc lưu"
                    value={`${stats.channelCount} kênh`}
                    sub={`${draft.history.length} mốc lịch sử`}
                  />
                </div>

                <TrendChart history={draft.history} />

                <Card variant="surface" padding="md" className="flex flex-col gap-3">
                  <h3 className="m-0 text-ui font-semibold text-text-strong-950">Phân rã theo từng kênh</h3>
                  {draft.channels.length === 0 ? (
                    <p className="m-0 text-secondary text-text-soft-400">Chưa có kênh nào.</p>
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="w-full border-collapse text-left text-ui">
                        <thead>
                          <tr className="border-b border-stroke-soft-200 text-section-label text-text-soft-400">
                            <th className="py-2 pr-3 font-medium">Kênh</th>
                            <th className="px-3 py-2 font-medium">Trạng thái</th>
                            <th className="px-3 py-2 text-right font-medium">Followers</th>
                            <th className="px-3 py-2 text-right font-medium">Tỷ trọng</th>
                            <th className="px-3 py-2 text-right font-medium">Views</th>
                            <th className="px-3 py-2 text-right font-medium">Comments</th>
                            <th className="pl-3 py-2 text-right font-medium">Video</th>
                          </tr>
                        </thead>
                        <tbody>
                          {draft.channels.map((ch, idx) => {
                            const pm = getPlatformMeta(ch.platform);
                            const st = getChannelStatusMeta(ch.status);
                            const share =
                              stats.totalFollowers > 0 && ch.followers
                                ? `${Math.round((ch.followers / stats.totalFollowers) * 100)}%`
                                : "—";
                            return (
                              <tr key={idx} className="border-b border-stroke-soft-200 last:border-b-0">
                                <td className="py-2 pr-3">
                                  <div className="flex items-center gap-2">
                                    <span className={cn("rounded-chip-sm border px-1.5 py-0.5 text-micro font-semibold", pm.badgeClass)}>
                                      {pm.short}
                                    </span>
                                    <span className="font-medium text-text-strong-950">
                                      {ch.name || ch.handle || pm.label}
                                    </span>
                                    {ch.handle && ch.name && (
                                      <span className="font-mono text-help text-text-soft-400">{ch.handle}</span>
                                    )}
                                  </div>
                                </td>
                                <td className="px-3 py-2">
                                  {st ? (
                                    <span className={cn("rounded-full px-2 py-0.5 text-micro", st.pillClass)}>
                                      {st.label}
                                    </span>
                                  ) : (
                                    <span className="text-text-soft-400">—</span>
                                  )}
                                </td>
                                <td className="px-3 py-2 text-right tabular-nums text-text-strong-950">
                                  {ch.followers !== null ? ch.followers.toLocaleString("en-US") : "—"}
                                </td>
                                <td className="px-3 py-2 text-right tabular-nums text-text-soft-400">{share}</td>
                                <td className="px-3 py-2 text-right tabular-nums text-text-strong-950">
                                  {ch.views !== null ? ch.views.toLocaleString("en-US") : "—"}
                                </td>
                                <td className="px-3 py-2 text-right tabular-nums text-text-strong-950">
                                  {(ch.comments ?? null) !== null ? ch.comments!.toLocaleString("en-US") : "—"}
                                </td>
                                <td className="pl-3 py-2 text-right tabular-nums text-text-strong-950">
                                  {ch.posts !== null ? ch.posts.toLocaleString("en-US") : "—"}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                </Card>

                <Card variant="surface" padding="md" className="flex flex-col gap-3">
                  <div className="flex items-center justify-between">
                    <h3 className="m-0 text-ui font-semibold text-text-strong-950">
                      Lịch sử các mốc số liệu ({draft.history.length})
                    </h3>
                    {canEdit && (
                      <Button
                        variant="neutral"
                        mode="stroke"
                        size="xsmall"
                        leftIcon={<ClockIcon className="size-3.5" />}
                        onClick={() => void saveAll(true)}
                      >
                        Lưu mốc mới
                      </Button>
                    )}
                  </div>
                  {draft.history.length === 0 ? (
                    <p className="m-0 text-secondary text-text-soft-400">
                      Chưa có mốc lịch sử nào được lưu.
                    </p>
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="w-full border-collapse text-left text-ui">
                        <thead>
                          <tr className="border-b border-stroke-soft-200 text-section-label text-text-soft-400">
                            <th className="py-2 pr-3 font-medium">Thời gian</th>
                            <th className="px-3 py-2 text-right font-medium">Followers</th>
                            <th className="px-3 py-2 text-right font-medium">Views</th>
                            <th className="px-3 py-2 text-right font-medium">Comments</th>
                            <th className="px-3 py-2 text-right font-medium">Video</th>
                            <th className="px-3 py-2 font-medium">Chi tiết kênh</th>
                            {canEdit && <th className="pl-3 py-2 text-right font-medium">Xóa</th>}
                          </tr>
                        </thead>
                        <tbody>
                          {[...draft.history].reverse().map((snap, revIdx) => {
                            const origIdx = draft.history.length - 1 - revIdx;
                            const prev = origIdx > 0 ? draft.history[origIdx - 1] : null;
                            const dF = prev ? snap.total_followers - prev.total_followers : null;
                            const dV = prev ? snap.total_views - prev.total_views : null;
                            const dC = prev ? (snap.total_comments ?? 0) - (prev.total_comments ?? 0) : null;
                            const dP = prev ? snap.total_posts - prev.total_posts : null;
                            return (
                              <tr key={`${snap.recorded_at}-${origIdx}`} className="border-b border-stroke-soft-200 last:border-b-0">
                                <td className="py-2 pr-3 text-secondary text-text-strong-950">
                                  {formatDossierStamp(snap.recorded_at)}
                                </td>
                                <td className="px-3 py-2 text-right tabular-nums">
                                  <span>{snap.total_followers.toLocaleString("en-US")}</span>
                                  {formatSignedDelta(dF) && (
                                    <span className={cn("ml-1 text-help", dF! > 0 ? "text-success-base" : "text-error-base")}>
                                      ({formatSignedDelta(dF)})
                                    </span>
                                  )}
                                </td>
                                <td className="px-3 py-2 text-right tabular-nums">
                                  <span>{snap.total_views.toLocaleString("en-US")}</span>
                                  {formatSignedDelta(dV) && (
                                    <span className={cn("ml-1 text-help", dV! > 0 ? "text-success-base" : "text-error-base")}>
                                      ({formatSignedDelta(dV)})
                                    </span>
                                  )}
                                </td>
                                <td className="px-3 py-2 text-right tabular-nums">
                                  <span>{(snap.total_comments ?? 0).toLocaleString("en-US")}</span>
                                  {formatSignedDelta(dC) && (
                                    <span className={cn("ml-1 text-help", dC! > 0 ? "text-success-base" : "text-error-base")}>
                                      ({formatSignedDelta(dC)})
                                    </span>
                                  )}
                                </td>
                                <td className="px-3 py-2 text-right tabular-nums">
                                  <span>{snap.total_posts.toLocaleString("en-US")}</span>
                                  {formatSignedDelta(dP) && (
                                    <span className={cn("ml-1 text-help", dP! > 0 ? "text-success-base" : "text-error-base")}>
                                      ({formatSignedDelta(dP)})
                                    </span>
                                  )}
                                </td>
                                <td className="px-3 py-2 text-help text-text-sub-600">
                                  {snap.by_channel && snap.by_channel.length > 0
                                    ? snap.by_channel
                                        .map((b) => {
                                          const pm = getPlatformMeta(b.platform);
                                          return `${pm.short}: ${formatCompactNum(b.followers)} flw`;
                                        })
                                        .join(" · ")
                                    : "—"}
                                </td>
                                {canEdit && (
                                  <td className="pl-3 py-2 text-right">
                                    <IconButton
                                      size="3xsmall"
                                      variant="neutral"
                                      mode="ghost"
                                      label="Xóa mốc này"
                                      icon={<DeleteIcon className="size-3.5 text-text-soft-400 hover:text-error-base" />}
                                      onClick={() =>
                                        setDraft((d) => ({
                                          ...d,
                                          history: d.history.filter((_, i) => i !== origIdx),
                                        }))
                                      }
                                    />
                                  </td>
                                )}
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                </Card>
              </div>
            )}

            {tab === "notes" && (
              <Card variant="surface" padding="md" className="flex flex-col gap-4">
                <Input
                  label="Ghi chú ngắn (hiện trên cột Notes ở bảng Profiles)"
                  disabled={!canEdit}
                  placeholder="vd: Kênh chính đang đẩy view tối 19h & 21h..."
                  value={shortNote}
                  onChange={(e) => setShortNote(e.target.value)}
                />
                <Textarea
                  label="Ghi chú vận hành chi tiết"
                  disabled={!canEdit}
                  placeholder="Ghi lịch đăng bài, lưu ý kháng gậy, nội dung đang test, checklist riêng cho profile này..."
                  className="min-h-[260px]"
                  value={draft.long_note}
                  onChange={(e) => setDraft((d) => ({ ...d, long_note: e.target.value }))}
                />
              </Card>
            )}
          </div>
        )}
      </PageBody>
    </>
  );
}

function KpiCard({
  label,
  value,
  sub,
  delta,
}: {
  label: string;
  value: string;
  sub?: string;
  delta?: number | null;
}) {
  const deltaText = formatSignedDelta(delta);
  return (
    <Card variant="tile" padding="sm" className="flex flex-col gap-1">
      <span className="text-help text-text-soft-400">{label}</span>
      <div className="flex items-baseline gap-2">
        <span className="text-page-title font-semibold tabular-nums text-text-strong-950">{value}</span>
        {deltaText && (
          <Badge color={delta! > 0 ? "success" : "error"} size="small">
            {deltaText}
          </Badge>
        )}
      </div>
      {sub && <span className="text-help text-text-soft-400">{sub}</span>}
    </Card>
  );
}
