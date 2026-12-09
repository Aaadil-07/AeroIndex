"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Card, get, inr } from "@/lib/api";

export default function DistributionPage() {
  const [routes, setRoutes] = useState<Card[] | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const res = await get<{ routes: Card[] }>("/api/overview");
      setRoutes(res.routes);
      setError("");
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "Failed to load fare distribution"
      );
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const available = (routes ?? []).filter(
    (r) => r.available && r.min_fare != null
  );
  const fares = available.map((r) => r.min_fare as number);
  const globalMin = fares.length > 0 ? Math.min(...fares) : null;
  const globalMax = fares.length > 0 ? Math.max(...fares) : null;
  const sortedFares = [...fares].sort((a, b) => a - b);
  const globalMedian =
    sortedFares.length > 0
      ? sortedFares[Math.floor(sortedFares.length / 2)]
      : null;

  return (
    <div className="wrap">
      <div className="page-header-bar">
        <div>
          <div className="eyebrow">SPREAD ANALYSIS</div>
          <h1>Fare distribution</h1>
          <p className="page-subtitle">
            Minimum fare spread across currently tracked domestic routes.
          </p>
        </div>
      </div>

      {error && <div className="alert">{error}</div>}

      <section className="stats">
        <div className="stat">
          <b>{inr(globalMin)}</b>
          <span>Lowest route minimum</span>
        </div>
        <div className="stat">
          <b>{inr(globalMedian)}</b>
          <span>Median route minimum</span>
        </div>
        <div className="stat">
          <b>{inr(globalMax)}</b>
          <span>Highest route minimum</span>
        </div>
        <div className="stat">
          <b>{available.length}</b>
          <span>Routes with active fares</span>
        </div>
      </section>

      <section className="panel">
        <div className="section-heading">
          <div>
            <div className="eyebrow">ROUTE COMPARISON</div>
            <h2>Relative fare positioning</h2>
          </div>
        </div>

        {routes === null ? (
          <div className="table-empty">Loading distribution…</div>
        ) : available.length === 0 ? (
          <div className="table-empty">No fare data available yet.</div>
        ) : (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Route</th>
                  <th>Date</th>
                  <th className="num">Lowest fare</th>
                  <th>Position across tracked routes</th>
                  <th>Source</th>
                </tr>
              </thead>
              <tbody>
                {[...available]
                  .sort((a, b) => (a.min_fare ?? 0) - (b.min_fare ?? 0))
                  .map((r) => {
                    const val = r.min_fare as number;
                    const span = (globalMax ?? val) - (globalMin ?? val) || 1;
                    const posPct = Math.max(
                      4,
                      Math.min(
                        96,
                        Math.round(((val - (globalMin ?? val)) / span) * 100)
                      )
                    );

                    return (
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
                        <td className="num table-fare">{inr(val)}</td>
                        <td>
                          <div className="range-track">
                            <div
                              className="range-fill"
                              style={{ left: 0, width: `${posPct}%` }}
                            />
                            <span
                              className="range-dot"
                              style={{ left: `${posPct}%` }}
                            />
                          </div>
                        </td>
                        <td>{r.cheapest_source || "—"}</td>
                      </tr>
                    );
                  })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
