"use client";

import { useParams, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import LineChart from "@/components/LineChart";
import {
  Analysis,
  History,
  Latest,
  ageText,
  get,
  inr,
  pct,
  post,
} from "@/lib/api";
import { useLive } from "@/lib/useLive";

const COLORS = [
  "var(--navy)",
  "var(--green)",
  "var(--amber)",
  "var(--red)",
  "var(--blue-bright)",
];

const isoDate = (d: Date) =>
  new Date(d.getTime() - d.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 10);

function RouteView() {
  const { origin, dest } = useParams<{ origin: string; dest: string }>();
  const sp = useSearchParams();
  const [date, setDate] = useState(
    sp.get("date") || isoDate(new Date(Date.now() + 7 * 864e5))
  );
  const [hours, setHours] = useState(24);
  const [latest, setLatest] = useState<Latest | null>(null);
  const [hist, setHist] = useState<History | null>(null);
  const [an, setAn] = useState<Analysis | null>(null);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  // Client-side boarding-pass filter, sort & target fare watch
  const [sourceFilter, setSourceFilter] = useState("ALL");
  const [sortBy, setSortBy] = useState<"fare" | "departure">("fare");
  const [targetInr, setTargetInr] = useState("");

  const p = useMemo(() => ({ origin, dest, date }), [origin, dest, date]);

  const load = useCallback(async () => {
    try {
      const [l, h, a] = await Promise.all([
        get<Latest>("/api/fares", p),
        get<History>("/api/history", { ...p, hours }),
        get<Analysis>("/api/analysis", p),
      ]);
      setLatest(l);
      setHist(h);
      setAn(a);
      setError("");
      if (l.refreshing) setBusy(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load route data");
    }
  }, [p, hours]);

  useEffect(() => {
    load();
    const t = setInterval(load, 60000);
    return () => clearInterval(t);
  }, [load]);

  const live = useLive((e) => {
    if (
      e.type === "fares_updated" &&
      e.origin === origin &&
      e.dest === dest &&
      e.date === date
    ) {
      setBusy(false);
      setMsg(
        e.status === "failed"
          ? "Refresh failed – showing the last good data."
          : "Fares updated."
      );
      load();
    }
  });

  async function refresh() {
    setBusy(true);
    setMsg("");
    try {
      const r = await post<{ status: string; retry_after_seconds?: number }>(
        "/api/refresh",
        p
      );
      if (r.status === "cooldown") {
        setBusy(false);
        setMsg(
          `Refreshed recently – try again in ${r.retry_after_seconds}s.`
        );
      } else {
        setMsg("Refreshing live fares… this can take a minute or two.");
      }
    } catch (e) {
      setBusy(false);
      setMsg(e instanceof Error ? e.message : "Refresh failed");
    }
  }

  const sources = Object.keys(hist?.by_source ?? {});
  const run = latest?.run;
  const rawFares = latest?.fares ?? [];
  const availableSources = Array.from(new Set(rawFares.map((f) => f.source)));
  const lowestFare =
    rawFares.length > 0 ? Math.min(...rawFares.map((f) => f.fare_inr)) : null;

  const targetPrice = Number(targetInr) > 0 ? Number(targetInr) : null;

  const visibleFares = useMemo(() => {
    const filtered =
      sourceFilter === "ALL"
        ? [...rawFares]
        : rawFares.filter((f) => f.source === sourceFilter);

    filtered.sort((a, b) => {
      if (sortBy === "departure") {
        return (a.departure || "").localeCompare(b.departure || "");
      }
      return a.fare_inr - b.fare_inr;
    });
    return filtered;
  }, [rawFares, sourceFilter, sortBy]);

  return (
    <div className="wrap">
      <div className="row">
        <Link href="/" className="back-link">
          ← Back to Assistant &amp; Search
        </Link>
      </div>

      <section className="route-header-card">
        <div className="row">
          <div className="grow">
            <div className="eyebrow">ROUTE INTELLIGENCE</div>
            <div className="route-title-row">
              <span className="airport-badge route-origin">{origin}</span>
              <span className="route-arrow">→</span>
              <span className="airport-badge route-destination">{dest}</span>
              <span className="route-date-pill">{date}</span>
            </div>
            <div className="muted" style={{ marginTop: 8 }}>
              <span className={`dot ${live ? "on" : ""}`} />{" "}
              {live ? "Live SSE connected" : "Reconnecting…"}
              {run && (
                <>
                  {" "}
                  · observed {ageText(run.age_seconds)}
                  {run.fallback_used ? " · includes API fallback" : ""}
                </>
              )}
            </div>
          </div>

          <div className="row">
            <input
              type="date"
              value={date}
              min={isoDate(new Date())}
              onChange={(e) => e.target.value && setDate(e.target.value)}
              aria-label="Travel date"
              className="date-input-light"
            />
            <button
              className="primary"
              onClick={refresh}
              disabled={busy}
              type="button"
            >
              {busy ? "Refreshing…" : "Refresh live"}
            </button>
          </div>
        </div>
      </section>

      {msg && (
        <div className="panel" style={{ padding: "12px 16px" }}>
          {msg}
        </div>
      )}
      {error && <div className="alert">{error}</div>}
      {run?.stale && (
        <div className="alert">
          These fares are more than a few hours old. Press “Refresh live” for
          current prices.
        </div>
      )}

      {latest && !latest.available && !error && (
        <div className="panel muted">
          No fares stored yet for this route and date. Press “Refresh live” to
          fetch them.
        </div>
      )}

      {an?.available && (
        <section className="panel">
          <div className="section-heading">
            <div>
              <div className="eyebrow">24-HOUR SNAPSHOT</div>
              <h2>Fare analysis</h2>
            </div>
          </div>

          <div className="stats">
            <div className="stat">
              <b>{inr(an.latest_min)}</b>
              <span>Cheapest now</span>
            </div>
            <div className="stat">
              <b>{inr(an.latest_median)}</b>
              <span>Median fare</span>
            </div>
            <div className="stat">
              <b>{an.trend ?? "–"}</b>
              <span>
                Trend
                {an.trend_pct_per_hour != null
                  ? ` (${an.trend_pct_per_hour}%/h)`
                  : ""}
              </span>
            </div>
            <div className="stat">
              <b>{pct(an.change_since_window_start_pct)}</b>
              <span>Change in window</span>
            </div>
            <div className="stat">
              <b>{an.volatility_pct != null ? `${an.volatility_pct}%` : "–"}</b>
              <span>Volatility</span>
            </div>
            <div className="stat">
              <b>
                {an.position_in_24h_range != null
                  ? `${Math.round(an.position_in_24h_range * 100)}%`
                  : "–"}
              </b>
              <span>24h range position</span>
            </div>
          </div>

          <div className="content-grid" style={{ marginTop: 16 }}>
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    <th>Source</th>
                    <th className="num">Cheapest</th>
                  </tr>
                </thead>
                <tbody>
                  {an.per_source_min?.map((s) => (
                    <tr key={s.source}>
                      <td>{s.source}</td>
                      <td className="num table-fare">{inr(s.min)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    <th>Departure window</th>
                    <th className="num">Flights</th>
                    <th className="num">Cheapest</th>
                  </tr>
                </thead>
                <tbody>
                  {an.departure_windows?.map((w) => (
                    <tr key={w.window}>
                      <td>{w.window}</td>
                      <td className="num">{w.flights}</td>
                      <td className="num table-fare">{inr(w.cheapest)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </section>
      )}

      <section className="panel">
        <div className="section-heading">
          <div>
            <div className="eyebrow">OBSERVED FLIGHTS</div>
            <h2>
              Boarding-pass fare observations ({visibleFares.length}
              {visibleFares.length !== rawFares.length
                ? ` of ${rawFares.length}`
                : ""}
              )
            </h2>
          </div>

          <div className="row" style={{ gap: 8 }}>
            <select
              aria-label="Filter by source"
              value={sourceFilter}
              onChange={(e) => setSourceFilter(e.target.value)}
            >
              <option value="ALL">All sources</option>
              {availableSources.map((src) => (
                <option key={src} value={src}>
                  {src}
                </option>
              ))}
            </select>

            <select
              aria-label="Sort flights"
              value={sortBy}
              onChange={(e) =>
                setSortBy(e.target.value as "fare" | "departure")
              }
            >
              <option value="fare">Sort: Lowest fare</option>
              <option value="departure">Sort: Departure time</option>
            </select>

            <input
              type="number"
              min={0}
              step={100}
              value={targetInr}
              onChange={(e) => setTargetInr(e.target.value)}
              placeholder="Target ₹ (optional)"
              aria-label="Highlight fares at or below target INR"
              className="text-input"
              style={{ width: 150 }}
            />
          </div>
        </div>

        {visibleFares.length === 0 ? (
          <div className="table-empty">
            No flight observations match the current filter.
          </div>
        ) : (
          <div className="boarding-pass-list">
            {visibleFares.map((f, i) => {
              const isLowest =
                lowestFare != null && f.fare_inr === lowestFare;
              const isUnderTarget =
                targetPrice != null && f.fare_inr <= targetPrice;

              return (
                <article
                  key={`${f.flight}-${f.source}-${i}`}
                  className={`boarding-pass ${isLowest ? "is-lowest" : ""} ${
                    isUnderTarget ? "is-target" : ""
                  }`}
                >
                  <div className="bp-main">
                    <div className="bp-top">
                      <div className="bp-flight">
                        <strong>{f.flight || "Flight"}</strong>
                        <span className="pill">{f.source}</span>
                        {f.provider !== "scraper" && (
                          <span className="pill">{f.provider}</span>
                        )}
                      </div>

                      <div className="row" style={{ gap: 6 }}>
                        {isUnderTarget && (
                          <span className="target-tag">
                            WITHIN TARGET ≤ {inr(targetPrice)}
                          </span>
                        )}
                        {isLowest && (
                          <span className="lowest-tag">LOWEST FARE</span>
                        )}
                      </div>
                    </div>

                    <div className="bp-legs">
                      <div className="bp-leg">
                        <span className="airport-badge route-origin">
                          {origin}
                        </span>
                        <b>{f.departure || "—"}</b>
                        <small>Departure</small>
                      </div>

                      <div className="bp-path" aria-hidden="true">
                        <span className="bp-line" />
                        <span className="bp-plane">✈</span>
                        <span className="bp-line" />
                      </div>

                      <div className="bp-leg">
                        <span className="airport-badge route-destination">
                          {dest}
                        </span>
                        <b>{f.arrival || "—"}</b>
                        <small>Arrival</small>
                      </div>
                    </div>
                  </div>

                  <div className="bp-stub">
                    <span className="bp-fare-label">OBSERVED FARE</span>
                    <div className="bp-fare">{inr(f.fare_inr)}</div>
                    <small className="muted">
                      {run ? ageText(run.age_seconds) : "Latest run"}
                    </small>
                  </div>
                </article>
              );
            })}
          </div>
        )}

        {latest && latest.workers.length > 0 && (
          <p className="panel-foot">
            Workers:{" "}
            {latest.workers
              .map((w) => `${w.source} (${w.status})`)
              .join(" · ")}
          </p>
        )}
      </section>

      <section className="panel">
        <div className="section-heading">
          <div>
            <div className="eyebrow">HISTORICAL MOVEMENT</div>
            <h2>Fare history</h2>
          </div>
          <select
            value={hours}
            onChange={(e) => setHours(+e.target.value)}
            aria-label="History window"
          >
            <option value={6}>6 hours</option>
            <option value={24}>24 hours</option>
            <option value={72}>3 days</option>
            <option value={168}>7 days</option>
          </select>
        </div>

        <LineChart
          format={inr}
          series={[
            {
              name: "Cheapest",
              color: "var(--navy)",
              points: (hist?.series ?? []).map((s) => ({
                ts: s.ts,
                min: s.min,
              })),
            },
            {
              name: "Median",
              color: "var(--muted)",
              dashed: true,
              points: (hist?.series ?? []).map((s) => ({
                ts: s.ts,
                min: s.median,
              })),
            },
            ...sources.map((s, i) => ({
              name: s,
              color: COLORS[i % COLORS.length],
              points: hist!.by_source[s],
            })),
          ]}
        />
      </section>
    </div>
  );
}

export default function Page() {
  return (
    <Suspense fallback={<p className="muted">Loading route intelligence…</p>}>
      <RouteView />
    </Suspense>
  );
}
