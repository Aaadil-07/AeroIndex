"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import LineChart from "@/components/LineChart";
import { Card, IndexData, get, inr, pct } from "@/lib/api";

export default function TrendsPage() {
  const [hours, setHours] = useState(72);
  const [index, setIndex] = useState<IndexData | null>(null);
  const [routes, setRoutes] = useState<Card[] | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const [idx, ov] = await Promise.all([
        get<IndexData>("/api/index", { hours }),
        get<{ routes: Card[] }>("/api/overview"),
      ]);
      setIndex(idx);
      setRoutes(ov.routes);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load market trends");
    }
  }, [hours]);

  useEffect(() => {
    load();
  }, [load]);

  const movers = [...(routes ?? [])]
    .filter((r) => r.available && r.change_24h_pct != null)
    .sort(
      (a, b) =>
        Math.abs(b.change_24h_pct ?? 0) - Math.abs(a.change_24h_pct ?? 0)
    );

  return (
    <div className="wrap">
      <div className="page-header-bar">
        <div>
          <div className="eyebrow">MARKET ANALYTICS</div>
          <h1>Market trends</h1>
          <p className="page-subtitle">
            Aggregate airfare index movement and 24-hour route price shifts.
          </p>
        </div>

        <select
          value={hours}
          onChange={(e) => setHours(+e.target.value)}
          aria-label="Trend lookback window"
        >
          <option value={24}>24 hours</option>
          <option value={72}>72 hours</option>
          <option value={168}>7 days</option>
        </select>
      </div>

      {error && <div className="alert">{error}</div>}

      <section className="panel">
        <div className="section-heading">
          <div>
            <div className="eyebrow">COMPOSITE MOVEMENT</div>
            <h2>Aeroindex trajectory ({hours}h)</h2>
          </div>
          <span className="period-label">
            {index?.n_series ?? 0} series tracked
          </span>
        </div>

        <LineChart
          height={250}
          format={(n) => n.toFixed(1)}
          series={[
            {
              name: "Aeroindex",
              color: "var(--navy)",
              points: (index?.series ?? []).map((p) => ({
                ts: p.ts,
                min: p.value,
              })),
            },
          ]}
        />
      </section>

      <section className="panel">
        <div className="section-heading">
          <div>
            <div className="eyebrow">24H ROUTE MOVERS</div>
            <h2>Largest fare movements</h2>
          </div>
        </div>

        {routes === null ? (
          <div className="table-empty">Loading route comparisons…</div>
        ) : movers.length === 0 ? (
          <div className="table-empty">
            Not enough 24-hour comparison points yet.
          </div>
        ) : (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Route</th>
                  <th>Date</th>
                  <th className="num">Current lowest</th>
                  <th className="num">24h change</th>
                  <th>Source</th>
                </tr>
              </thead>
              <tbody>
                {movers.map((r) => (
                  <tr key={`${r.origin}-${r.dest}-${r.date}`}>
                    <td>
                      <Link
                        href={`/route/${r.origin}/${r.dest}?date=${r.date}`}
                        className="table-route"
                      >
                        {r.origin} → {r.dest}
                      </Link>
                    </td>
                    <td>{r.date}</td>
                    <td className="num table-fare">{inr(r.min_fare)}</td>
                    <td className="num">{pct(r.change_24h_pct)}</td>
                    <td>{r.cheapest_source || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
