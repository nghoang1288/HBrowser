import { useEffect, useState } from "react";
import { openUrl } from "@tauri-apps/plugin-opener";
import {
  Badge,
  Button,
  CopyButton,
  IconButton,
  Input,
  Select,
  Tooltip,
  cn,
} from "@proxyshard/shardx-ui-kit";
import {
  AddIcon,
  DeleteIcon,
  ExternalLinkIcon,
  SaveIcon,
} from "../../../shared/icons";
import { clip } from "../../../shared/lib/clipboard";
import { toast } from "../../../shared/model/toast";
import { useNav } from "../../../shared/model/navigation";
import { useT } from "../../../shared/i18n";
import { PeekSection, PropertyRow, PropertyValue as Value } from "../../../shared/ui/peek";
import {
  PLATFORM_LIST,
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
} from "../../../entities/profile";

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

export function AccountDossierSection({ profile }: { profile: ProfileMeta }) {
  const t = useT();
  const setAccountInfo = useProfile((s) => s.setAccountInfo);
  const openChannelProfile = useNav((s) => s.openChannelProfile);
  const locked = isProtected(profile);
  const canEdit = may(profile, "edit") && !locked;

  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [draft, setDraft] = useState<ProfileAccountInfo>(() => cloneAccountInfo(profile.account_info));

  useEffect(() => {
    setEditing(false);
    setSaving(false);
    setDraft(cloneAccountInfo(profile.account_info));
  }, [profile.id]);

  useEffect(() => {
    if (!editing) {
      setDraft(cloneAccountInfo(profile.account_info));
    }
  }, [profile.account_info, editing]);

  const info = profile.account_info ?? null;
  const stats = aggregateAccountStats(info);
  const hasAnyContent = Boolean(
    info &&
      (info.email?.trim() ||
        info.facebook_account?.trim() ||
        info.long_note?.trim() ||
        (info.channels && info.channels.length > 0)),
  );

  const copyText = async (text: string) => {
    await clip.write(text);
    toast.ok(t("kit.copied"));
  };

  const openExternal = (raw: string) => {
    const url = safeUrl(raw);
    if (!url) return;
    void openUrl(url).catch(() => {});
  };

  const handleSave = async () => {
    setSaving(true);
    const cleaned: ProfileAccountInfo = {
      ...draft,
      email: draft.email.trim(),
      email_note: draft.email_note.trim(),
      facebook_account: draft.facebook_account.trim(),
      facebook_url: draft.facebook_url.trim(),
      long_note: draft.long_note,
      channels: draft.channels
        .filter(
          (c) =>
            c.name.trim() ||
            c.handle.trim() ||
            c.url.trim() ||
            c.external_id.trim() ||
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
    const saved = await setAccountInfo(profile.id, cleaned, false);
    setSaving(false);
    if (saved) {
      setEditing(false);
      toast.saved(`Đã lưu hồ sơ “${profile.name}”`);
    }
  };

  const action = locked ? undefined : (
    <div className="flex items-center gap-1">
      {canEdit && !editing && (
        <Button
          variant="neutral"
          mode="ghost"
          size="3xsmall"
          className="-my-1"
          onClick={() => {
            setDraft(cloneAccountInfo(profile.account_info));
            setEditing(true);
          }}
        >
          {hasAnyContent ? "Sửa nhanh" : "+ Thêm"}
        </Button>
      )}
      <Button
        variant="neutral"
        mode="ghost"
        size="3xsmall"
        className="-my-1 -mr-1.5"
        rightIcon={<ExternalLinkIcon className="size-3" />}
        onClick={() => void openChannelProfile(profile.id)}
      >
        Chi tiết
      </Button>
    </div>
  );

  return (
    <PeekSection id="account" title="Tài khoản & Số liệu" action={action}>
      {locked ? (
        <p data-account-locked className="m-0 px-1 text-help text-text-sub-600">
          Mở khóa profile để xem email, tài khoản FB và số liệu kênh.
        </p>
      ) : editing ? (
        <div className="flex flex-col gap-2.5">
          <div className="grid grid-cols-1 gap-2">
            <Input
              label="Email chính"
              inputSize="xsmall"
              technical
              placeholder="vd: account@gmail.com"
              value={draft.email}
              onChange={(e) => setDraft((d) => ({ ...d, email: e.target.value }))}
            />
            <Input
              label="Ghi chú Email"
              inputSize="xsmall"
              placeholder="Mail khôi phục / lưu ý..."
              value={draft.email_note}
              onChange={(e) => setDraft((d) => ({ ...d, email_note: e.target.value }))}
            />
            <Input
              label="Nick Facebook gốc"
              inputSize="xsmall"
              placeholder="vd: Trần Hg"
              value={draft.facebook_account}
              onChange={(e) => setDraft((d) => ({ ...d, facebook_account: e.target.value }))}
            />
          </div>

          <div className="flex items-center justify-between pt-1">
            <span className="text-secondary font-medium text-text-sub-600">
              Kênh & Số liệu ({draft.channels.length})
            </span>
            <Button
              variant="neutral"
              mode="stroke"
              size="3xsmall"
              leftIcon={<AddIcon className="size-3" />}
              onClick={() =>
                setDraft((d) => ({
                  ...d,
                  channels: [...d.channels, emptyChannelStat("facebook")],
                }))
              }
            >
              Thêm kênh
            </Button>
          </div>

          <div className="flex flex-col gap-2">
            {draft.channels.map((ch, idx) => (
              <div
                key={idx}
                className="flex flex-col gap-1.5 rounded-card border border-stroke-soft-200 bg-bg-weak-50 p-2"
              >
                <div className="flex items-center gap-1.5">
                  <div className="w-[120px] shrink-0">
                    <Select
                      size="xsmall"
                      aria-label="Nền tảng"
                      value={ch.platform}
                      options={PLATFORM_LIST.map((p) => ({ value: p.id, label: p.short + " · " + p.label.split(" /")[0] }))}
                      onChange={(val) =>
                        setDraft((d) => ({
                          ...d,
                          channels: d.channels.map((item, i) =>
                            i === idx ? { ...item, platform: val as ProfileChannelPlatform } : item,
                          ),
                        }))
                      }
                    />
                  </div>
                  <Input
                    inputSize="xsmall"
                    wrapperClassName="min-w-0 flex-1"
                    placeholder="Tên kênh / Page"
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
                  <IconButton
                    size="2xsmall"
                    variant="neutral"
                    mode="ghost"
                    label="Xóa kênh"
                    icon={<DeleteIcon className="size-3.5 text-error-base" />}
                    onClick={() =>
                      setDraft((d) => ({
                        ...d,
                        channels: d.channels.filter((_, i) => i !== idx),
                      }))
                    }
                  />
                </div>
                <div className="grid grid-cols-2 gap-1.5">
                  <Input
                    inputSize="xsmall"
                    technical
                    placeholder="@handle / ID"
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
                  <Input
                    inputSize="xsmall"
                    technical
                    placeholder="MBS / UC ID"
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
                </div>
                <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4">
                  <Input
                    inputSize="xsmall"
                    placeholder="Followers"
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
                    inputSize="xsmall"
                    placeholder="Views"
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
                    inputSize="xsmall"
                    placeholder="Comments"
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
                    inputSize="xsmall"
                    placeholder="Số video"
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
                </div>
              </div>
            ))}
          </div>

          <div className="flex items-center justify-end gap-1.5 pt-1">
            <Button
              variant="neutral"
              mode="stroke"
              size="3xsmall"
              disabled={saving}
              onClick={() => {
                setDraft(cloneAccountInfo(profile.account_info));
                setEditing(false);
              }}
            >
              Hủy
            </Button>
            <Button
              variant="primary"
              size="3xsmall"
              isLoading={saving}
              leftIcon={<SaveIcon className="size-3" />}
              onClick={() => void handleSave()}
            >
              Lưu
            </Button>
          </div>
        </div>
      ) : !hasAnyContent ? (
        <div className="flex flex-col gap-2 px-1">
          <p className="m-0 text-help text-text-soft-400">
            Chưa ghi chú email, FB hay kênh MXH cho profile này.
          </p>
          <div className="flex flex-wrap gap-1.5">
            {canEdit && (
              <Button
                variant="neutral"
                mode="stroke"
                size="3xsmall"
                leftIcon={<AddIcon className="size-3" />}
                onClick={() => {
                  setDraft(cloneAccountInfo(profile.account_info));
                  setEditing(true);
                }}
              >
                Thêm nhanh
              </Button>
            )}
            <Button
              variant="neutral"
              mode="ghost"
              size="3xsmall"
              rightIcon={<ExternalLinkIcon className="size-3" />}
              onClick={() => void openChannelProfile(profile.id)}
            >
              Mở Hồ sơ Kênh
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-col gap-2.5">
          <div className="flex flex-col gap-[2px]">
            <PropertyRow id="account-email" label="Email">
              {() => (
                <div className="flex min-w-0 flex-1 items-center gap-1">
                  <Value empty={!info?.email} wrap={Boolean(info?.email_note)}>
                    {info?.email ? (
                      <span className="flex min-w-0 flex-col">
                        <span data-selectable className="truncate font-mono text-secondary text-text-strong-950">
                          {info.email}
                        </span>
                        {info.email_note && (
                          <span className="truncate text-help text-text-soft-400">{info.email_note}</span>
                        )}
                      </span>
                    ) : (
                      <span className="truncate">Chưa gắn email</span>
                    )}
                  </Value>
                  {info?.email && (
                    <CopyButton size="3xsmall" label="Copy email" onCopy={() => copyText(info.email)} />
                  )}
                </div>
              )}
            </PropertyRow>

            <PropertyRow id="account-fb" label="Facebook gốc">
              {() => (
                <div className="flex min-w-0 flex-1 items-center gap-1">
                  <Value empty={!info?.facebook_account}>
                    <span data-selectable className="truncate">
                      {info?.facebook_account || "Chưa gắn Facebook"}
                    </span>
                  </Value>
                  {info?.facebook_account && (
                    <CopyButton
                      size="3xsmall"
                      label="Copy Facebook"
                      onCopy={() => copyText(info.facebook_account)}
                    />
                  )}
                  {info?.facebook_url && (
                    <IconButton
                      size="3xsmall"
                      variant="neutral"
                      mode="ghost"
                      label="Mở Facebook"
                      icon={<ExternalLinkIcon className="size-3" />}
                      onClick={() => openExternal(info.facebook_url)}
                    />
                  )}
                </div>
              )}
            </PropertyRow>
          </div>

          {info && info.channels.length > 0 && (
            <div className="flex flex-col gap-1.5">
              {info.channels.map((ch, idx) => {
                const pm = getPlatformMeta(ch.platform);
                const st = getChannelStatusMeta(ch.status);
                const label = ch.name || ch.handle || ch.external_id || pm.label;
                return (
                  <div
                    key={idx}
                    className="flex flex-col gap-1 rounded-card border border-stroke-soft-200 bg-bg-weak-50 px-2.5 py-2"
                  >
                    <div className="flex items-center gap-1.5">
                      <span
                        className={cn(
                          "inline-flex shrink-0 items-center rounded border px-1.5 py-0.5 text-[10px] font-semibold leading-none",
                          pm.badgeClass,
                        )}
                      >
                        {pm.short}
                      </span>
                      <Tooltip content={[ch.name, ch.handle, ch.external_id ? `ID: ${ch.external_id}` : ""].filter(Boolean).join(" · ") || undefined}>
                        <span data-selectable className="min-w-0 flex-1 truncate text-ui font-medium text-text-strong-950">
                          {label}
                        </span>
                      </Tooltip>
                      {st && (
                        <span className={cn("shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-medium leading-none", st.pillClass)}>
                          {st.label}
                        </span>
                      )}
                      {(ch.handle || ch.external_id) && (
                        <CopyButton
                          size="3xsmall"
                          label="Copy handle / ID"
                          onCopy={() => copyText(ch.handle || ch.external_id)}
                        />
                      )}
                      {ch.url && (
                        <IconButton
                          size="3xsmall"
                          variant="neutral"
                          mode="ghost"
                          label="Mở kênh"
                          icon={<ExternalLinkIcon className="size-3" />}
                          onClick={() => openExternal(ch.url)}
                        />
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-help text-text-sub-600 tabular-nums">
                      {ch.handle && ch.name && (
                        <span data-selectable className="truncate font-mono text-text-soft-400">
                          {ch.handle}
                        </span>
                      )}
                      <span>
                        <strong className="font-medium text-text-strong-950">{formatCompactNum(ch.followers)}</strong> flw
                      </span>
                      <span>
                        <strong className="font-medium text-text-strong-950">{formatCompactNum(ch.views)}</strong> view
                      </span>
                      <span>
                        <strong className="font-medium text-text-strong-950">{formatCompactNum(ch.comments ?? null)}</strong> cmt
                      </span>
                      <span>
                        <strong className="font-medium text-text-strong-950">{formatCompactNum(ch.posts)}</strong> bài
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {stats.hasMetrics && (
            <div className="flex items-center justify-between gap-2 rounded-control bg-bg-weak-50 px-2.5 py-1.5 text-help text-text-sub-600">
              <div className="flex flex-wrap items-center gap-2 tabular-nums">
                <span>
                  Tổng <strong className="text-text-strong-950">{formatCompactNum(stats.totalFollowers)}</strong> flw
                </span>
                {formatSignedDelta(stats.deltaFollowers) && (
                  <Badge color={stats.deltaFollowers! > 0 ? "success" : "error"} size="small">
                    {formatSignedDelta(stats.deltaFollowers)}
                  </Badge>
                )}
                <span>· {formatCompactNum(stats.totalViews)} view</span>
                <span>· {formatCompactNum(stats.totalComments)} cmt</span>
                <span>· {formatCompactNum(stats.totalPosts)} bài</span>
              </div>
              {info?.stats_updated_at && (
                <span className="shrink-0 text-[11px] text-text-soft-400">
                  {formatDossierStamp(info.stats_updated_at)}
                </span>
              )}
            </div>
          )}
        </div>
      )}
    </PeekSection>
  );
}
