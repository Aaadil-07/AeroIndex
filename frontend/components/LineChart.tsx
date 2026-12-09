"use client";

import { useState } from "react";
import { Point } from "@/lib/api";

export type Series = {
  name: string;
  color: string;
  points: Point[];
  dashed?: boolean;
};

const fmtStamp = (iso: string, multiDay: boolean) => {
  const d = new Date(iso);
  if (multiDay) {
    return d.toLocaleDateString("en-IN", {
      day: "2-digit",
      month: "short",
    });
  }
  return d.toLocaleTimeString("en-IN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
};

/** Dependency-free responsive SVG line chart with hover readout. */
export default function LineChart({
  series,
  height = 220,
  format = (n: number) => String(Math.round(n)),
}: {
  series: Series[];
  height?: number;
  format?: (n: number) => string;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const all = series.flatMap((s) => s.points);

  if (all.length === 0) {
    return (
      <div className="empty" style={{ height }}>
        No history yet
      </div>
    );
  }

  const W = 800;
  const H = height;
  const pad = { l: 64, r: 16, t: 12, b: 26 };

  const xs = all.map((p) => +new Date(p.ts));
  const x0 = Math.min(...xs);
  const x1 = Math.max(...xs);
  const multiDay = x1 - x0 > 36 * 3600 * 1000;

  const ys = all.map((p) => p.min);
  let y0 = Math.min(...ys);
  let y1 = Math.max(...ys);
  const span = y1 - y0 || Math.max(1, y1 * 0.05);
  y0 -= span * 0.15;
  y1 += span * 0.15;

  const X = (t: number) =>
    pad.l +
    (x1 === x0
      ? (W - pad.l - pad.r) / 2
      : ((t - x0) / (x1 - x0)) * (W - pad.l - pad.r));
  const Y = (v: number) =>
    pad.t + (1 - (v - y0) / (y1 - y0)) * (H - pad.t - pad.b);

  const ticks = [0, 0.5, 1].map((f) => y0 + (y1 - y0) * f);
  const mainSeries = series.find((s) => s.points.length > 0) ?? series[0];
  const main = mainSeries.points;
  const hp = hover != null && main[hover] ? main[hover] : null;

  return (
    <div className="chart-wrap">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        width="100%"
        role="img"
        aria-label="Fare history chart"
        onMouseLeave={() => setHover(null)}
        onMouseMove={(e) => {
          if (main.length === 0) return;
          const r = e.currentTarget.getBoundingClientRect();
          const t =
            x0 +
            ((((e.clientX - r.left) / r.width) * W - pad.l) /
              (W - pad.l - pad.r)) *
              (x1 - x0);
          let best = 0;
          main.forEach((p, i) => {
            if (
              Math.abs(+new Date(p.ts) - t) <
              Math.abs(+new Date(main[best].ts) - t)
            ) {
              best = i;
            }
          });
          setHover(best);
        }}
      >
        {ticks.map((v, i) => (
          <g key={i}>
            <line
              x1={pad.l}
              x2={W - pad.r}
              y1={Y(v)}
              y2={Y(v)}
              className="grid"
            />
            <text
              x={pad.l - 8}
              y={Y(v) + 4}
              textAnchor="end"
              className="axis"
            >
              {format(v)}
            </text>
          </g>
        ))}

        <text x={pad.l} y={H - 6} className="axis">
          {fmtStamp(new Date(x0).toISOString(), multiDay)}
        </text>
        <text x={W - pad.r} y={H - 6} textAnchor="end" className="axis">
          {fmtStamp(new Date(x1).toISOString(), multiDay)}
        </text>

        {series.map(
          (s) =>
            s.points.length > 0 && (
              <polyline
                key={s.name}
                fill="none"
                stroke={s.color}
                strokeWidth={s === mainSeries ? 2.5 : 1.75}
                strokeDasharray={s.dashed ? "5 4" : undefined}
                strokeLinejoin="round"
                points={s.points
                  .map((p) => `${X(+new Date(p.ts))},${Y(p.min)}`)
                  .join(" ")}
              />
            )
        )}

        {main.length === 1 && (
          <circle
            cx={X(+new Date(main[0].ts))}
            cy={Y(main[0].min)}
            r={4}
            fill={mainSeries.color}
          />
        )}

        {hp && (
          <>
            <line
              x1={X(+new Date(hp.ts))}
              x2={X(+new Date(hp.ts))}
              y1={pad.t}
              y2={H - pad.b}
              className="cursor"
            />
            <circle
              cx={X(+new Date(hp.ts))}
              cy={Y(hp.min)}
              r={4.5}
              fill={mainSeries.color}
            />
          </>
        )}
      </svg>

      <div className="legend">
        {series.map((s) => (
          <span key={s.name}>
            <i style={{ background: s.color }} />
            {s.name}
          </span>
        ))}
        {hp && (
          <b className="readout">
            {fmtStamp(hp.ts, multiDay)} · {format(hp.min)}
          </b>
        )}
      </div>
    </div>
  );
}

export function Spark({ points, up }: { points: Point[]; up?: boolean }) {
  if (points.length < 2) return <svg className="spark" viewBox="0 0 100 28" />;
  const ys = points.map((p) => p.min);
  const lo = Math.min(...ys);
  const hi = Math.max(...ys) || 1;
  const d = points
    .map(
      (p, i) =>
        `${(i / (points.length - 1)) * 100},${
          26 - ((p.min - lo) / (hi - lo || 1)) * 24
        }`
    )
    .join(" ");

  return (
    <svg
      className="spark"
      viewBox="0 0 100 28"
      preserveAspectRatio="none"
      aria-hidden
    >
      <polyline
        points={d}
        fill="none"
        stroke={up ? "var(--up)" : "var(--down)"}
        strokeWidth="2"
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}
