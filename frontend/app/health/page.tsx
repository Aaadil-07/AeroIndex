"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Card, ageText, get } from "@/lib/api";
import { useLive } from "@/lib/useLive";

export default function CollectionHealthPage() {
  const [routes, setRoutes] = useState<Card[] | null>(null);
  const [error, setError] = useState("");
  const live = useLive((ev) => {
    if (ev.type === "fares_updated") load();
  });

  const load = useCallback(async () => {
    try {
      const res = await get<{ routes: Card[] }>("/api/overview");
      setRoutes(res.routes);
      setError("");
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "Unable to reach backend overview API"
      );
    }
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [load]);

  const list = routes ?? [];
  const freshCount = list.filter((r) => r.run && !r.run.stale).length;
  const staleCount = list.filter((r) => r.run?.stale).length;
  const fallbackCount = list.filter((r) => r.run?.fallback_used).length;

  return (
    <div className="wrap">
      <div className="page-header-bar">
        <div>
          <div className="eyebrow">OPERATIONS</div>
          <h1>Collection health</h1>
          <p className="page-subtitle">
            Live backend stream status and route collection freshness from{" "}
            <code>/api/overview</code>.
          </p>
        </div>

        <button type="button" className="secondary" onClick={load}>
          Check now
        </button>
      </div>

      {error && (
        <div className="alert">
          <span>{error}</span>
          <button type="button" onClick={load}>
            Retry
          </button>
        </div>
      )}

      <section className="stats">
        <div className="stat">
          <b>{live ? "Connected" : "Waiting"}</b>
          <span>SSE event stream</span>
        </div>
        <div className="stat">
          <b>{routes === null ? "—" : freshCount}</b>
          <span>Fresh route runs</span>
        </div>
        <div className="stat">
          <b>{routes === null ? "—" : staleCount}</b>
          <span>Stale route runs</span>
        </div>
        <div className="stat">
          <b>{routes === null ? "—" : fallbackCount}</b>
          <span>Runs using fallback</span>
        </div>
      </section>

      <section className="panel">
        <div className="section-heading">
          <div>
            <div className="eyebrow">RECENT ROUTE RUNS</div>
            <h2>Collection status by route</h2>
          </div>
        </div>

        {routes === null ? (
          <div className="table-empty">Checking collection runs…</div>
        ) : list.length === 0 ? (
          <div className="table-empty">No route collection runs reported.</div>
        ) : (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Route</th>
                  <th>Date</th>
                  <th>Status</th>
                  <th>Freshness</th>
                  <th>Fallback</th>
                  <th>Cheapest source</th>
                </tr>
              </thead>
              <tbody>
                {list.map((r) => (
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
                    <td>
                      <span className="pill">
                        {!r.run
                          ? "No run"
                          : r.run.stale
                          ? "Stale"
                          : "Fresh"}
                      </span>
                    </td>
                    <td className="muted">
                      {ageText(r.run?.age_seconds) || "—"}
                    </td>
                    <td>{r.run?.fallback_used ? "Yes" : "No"}</td>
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
