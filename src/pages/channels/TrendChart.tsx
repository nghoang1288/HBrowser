import { useMemo, useState } from "react";
import { Card, SegmentControl } from "@proxyshard/shardx-ui-kit";
import {
  formatCompactNum,
  formatDossierStamp,
  formatSignedDelta,
  formatSnapshotShortDate,
  type ProfileStatsSnapshot,
} from "../../entities/profile";

type ChartMetric = "total_followers" | "total_views" | "total_comments" | "total_posts";

const METRIC_META: Record<ChartMetric, { label: string; stroke: string; fill: string }> = {
  total_followers: { label: "Followers", stroke: "#2563eb", fill: "rgba(37, 99, 235, 0.14)" },
  total_views: { label: "Views", stroke: "#16a34a", fill: "rgba(22, 163, 74, 0.14)" },
  total_comments: { label: "Comments", stroke: "#9333ea", fill: "rgba(147, 51, 234, 0.14)" },
  total_posts: { label: "Số video", stroke: "#d97706", fill: "rgba(217, 119, 6, 0.14)" },
};

export function TrendChart({ history }: { history: ProfileStatsSnapshot[] }) {
  const [metric, setMetric] = useState<ChartMetric>("total_followers");
  const meta = METRIC_META[metric];

  const points = useMemo(() => {
    return history.map((snap, idx) => ({
      idx,
      value: snap[metric] ?? 0,
      shortDate: formatSnapshotShortDate(snap.recorded_at),
      fullDate: formatDossierStamp(snap.recorded_at),
    }));
  }, [history, metric]);

  const width = 640;
  const height = 190;
  const padLeft = 52;
  const padRight = 20;
  const padTop = 18;
  const padBottom = 30;
  const innerW = width - padLeft - padRight;
  const innerH = height - padTop - padBottom;

  const { minVal, maxVal, coords, polylinePoints, areaPath, netDelta } = useMemo(() => {
    if (points.length === 0) {
      return { minVal: 0, maxVal: 0, coords: [] as { x: number; y: number; value: number; shortDate: string; fullDate: string }[], polylinePoints: "", areaPath: "", netDelta: null as number | null };
    }
    const vals = points.map((p) => p.value);
    const rawMin = Math.min(...vals);
    const rawMax = Math.max(...vals);
    const span = rawMax - rawMin;
    const minV = span === 0 ? Math.max(0, Math.floor(rawMin * 0.9)) : Math.max(0, Math.floor(rawMin - span * 0.12));
    const maxV = span === 0 ? Math.max(10, Math.ceil(rawMax * 1.1) || 10) : Math.ceil(rawMax + span * 0.12);
    const denom = Math.max(1, maxV - minV);

    const mapped = points.map((p, i) => {
      const x =
        points.length === 1
          ? padLeft + innerW / 2
          : padLeft + (i / (points.length - 1)) * innerW;
      const y = padTop + (1 - (p.value - minV) / denom) * innerH;
      return { x, y, value: p.value, shortDate: p.shortDate, fullDate: p.fullDate };
    });

    const poly = mapped.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
    const baseY = (padTop + innerH).toFixed(1);
    const area =
      mapped.length >= 2
        ? `M ${mapped[0].x.toFixed(1)},${baseY} L ${mapped.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" L ")} L ${mapped[mapped.length - 1].x.toFixed(1)},${baseY} Z`
        : "";
    const delta = points.length >= 2 ? points[points.length - 1].value - points[0].value : null;

    return { minVal: minV, maxVal: maxV, coords: mapped, polylinePoints: poly, areaPath: area, netDelta: delta };
  }, [points, innerW, innerH]);

  const deltaLabel = formatSignedDelta(netDelta);

  return (
    <Card variant="surface" padding="md" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h3 className="m-0 text-ui font-semibold text-text-strong-950">Biểu đồ tăng trưởng</h3>
          {deltaLabel && (
            <span className="rounded-full bg-bg-weak-50 px-2 py-0.5 text-help font-medium tabular-nums text-text-sub-600">
              {deltaLabel} từ mốc đầu
            </span>
          )}
        </div>
        <SegmentControl
          fit
          size="xsmall"
          aria-label="Chỉ số biểu đồ"
          value={metric}
          onChange={(v) => setMetric(v as ChartMetric)}
          items={[
            { value: "total_followers", label: "Followers" },
            { value: "total_views", label: "Views" },
            { value: "total_comments", label: "Comments" },
            { value: "total_posts", label: "Số video" },
          ]}
        />
      </div>

      {points.length === 0 ? (
        <div className="flex h-[150px] items-center justify-center rounded-control border border-dashed border-stroke-soft-200 text-secondary text-text-soft-400">
          Chưa có mốc lịch sử nào. Nhập số liệu ở tab Tài khoản & Kênh rồi bấm Lưu hoặc Lưu mốc ngay.
        </div>
      ) : (
        <div className="w-full overflow-x-auto">
          <svg
            viewBox={`0 0 ${width} ${height}`}
            className="h-[190px] w-full min-w-[420px] select-none"
            role="img"
            aria-label={`Biểu đồ ${meta.label}`}
          >
            {[0, 0.5, 1].map((ratio, idx) => {
              const y = padTop + ratio * innerH;
              const val = Math.round(maxVal - ratio * (maxVal - minVal));
              return (
                <g key={idx}>
                  <line
                    x1={padLeft}
                    y1={y}
                    x2={width - padRight}
                    y2={y}
                    stroke="currentColor"
                    strokeOpacity={0.12}
                    strokeDasharray={idx === 2 ? undefined : "3 3"}
                  />
                  <text
                    x={padLeft - 8}
                    y={y + 4}
                    textAnchor="end"
                    className="fill-text-soft-400 text-micro font-normal tabular-nums"
                  >
                    {formatCompactNum(val)}
                  </text>
                </g>
              );
            })}

            {areaPath && <path d={areaPath} fill={meta.fill} />}
            {coords.length >= 2 && (
              <polyline
                fill="none"
                stroke={meta.stroke}
                strokeWidth="2.2"
                strokeLinecap="round"
                strokeLinejoin="round"
                points={polylinePoints}
              />
            )}

            {coords.map((c, idx) => {
              const showLabel =
                coords.length <= 8 ||
                idx === 0 ||
                idx === coords.length - 1 ||
                idx % Math.ceil(coords.length / 6) === 0;
              return (
                <g key={idx}>
                  <circle
                    cx={c.x}
                    cy={c.y}
                    r={coords.length === 1 ? 5.5 : 3.8}
                    fill={meta.stroke}
                    stroke="var(--bg-white-0, #ffffff)"
                    strokeWidth="1.5"
                  >
                    <title>{`${c.fullDate}: ${c.value.toLocaleString("en-US")} ${meta.label}`}</title>
                  </circle>
                  {(coords.length === 1 || idx === coords.length - 1) && (
                    <text
                      x={c.x}
                      y={Math.max(12, c.y - 9)}
                      textAnchor="middle"
                      className="fill-text-strong-950 text-micro font-semibold tabular-nums"
                    >
                      {formatCompactNum(c.value)}
                    </text>
                  )}
                  {showLabel && (
                    <text
                      x={c.x}
                      y={height - 8}
                      textAnchor="middle"
                      className="fill-text-soft-400 text-micro font-normal tabular-nums"
                    >
                      {c.shortDate}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>
          {points.length === 1 && (
            <p className="m-0 pt-1 text-center text-help text-text-soft-400">
              Đang có 1 mốc ({points[0].fullDate}). Khi cập nhật số liệu sang ngày mới hoặc bấm Lưu mốc ngay sẽ vẽ đường tăng trưởng.
            </p>
          )}
        </div>
      )}
    </Card>
  );
}
