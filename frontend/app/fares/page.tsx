
"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Card, ageText, get, inr, pct, post, del } from "@/lib/api";
import { useLive } from "@/lib/useLive";

type Favorite = {
  id: number;
  origin: string;
  dest: string;
  travel_date: string;
  refresh_minutes: number;
  active: boolean;
  created_at: string;
};

export default function LiveFaresPage() {
  const [routes, setRoutes] = useState<Card[] | null>(null);
  const [favorites, setFavorites] = useState<Favorite[]>([]);
  const [onlyAvailable, setOnlyAvailable] = useState(false);
  const [refreshingKey, setRefreshingKey] = useState<string | null>(null);
  const [favoriteBusyKey, setFavoriteBusyKey] = useState<string | null>(null);
  const [refreshMessage, setRefreshMessage] = useState("");
  const [favoriteMessage, setFavoriteMessage] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const res = await get<{ routes: Card[] }>("/api/overview");
      setRoutes(res.routes);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load live fares");
    }
  }, []);

  const loadFavorites = useCallback(async () => {
    try {
      const res = await get<{ favorites: Favorite[] }>("/api/favorites");
      setFavorites(res.favorites);
    } catch (e) {
      setFavoriteMessage(
        e instanceof Error ? e.message : "Failed to load favourites."
      );
    }
  }, []);

  const isFavorite = (r: Card) =>
    favorites.some(
      (f) =>
        f.origin.trim() === r.origin &&
        f.dest.trim() === r.dest &&
        f.travel_date === r.date &&
        f.active
    );

  const toggleFavorite = async (r: Card) => {
    const key = `${r.origin}-${r.dest}-${r.date}`;

    setFavoriteBusyKey(key);
    setFavoriteMessage("");

    try {
      if (isFavorite(r)) {
        await del("/api/favorites", {
          origin: r.origin,
          dest: r.dest,
          travel_date: r.date,
        });

        setFavoriteMessage(
          `${r.origin} → ${r.dest} removed from favourites.`
        );
      } else {
        await post("/api/favorites", undefined, {
          origin: r.origin,
          dest: r.dest,
          travel_date: r.date,
        });

        setFavoriteMessage(
          `${r.origin} → ${r.dest} added to favourites.`
        );
      }

      await loadFavorites();
    } catch (e) {
      setFavoriteMessage(
        e instanceof Error ? e.message : "Favourite update failed."
      );
    } finally {
      setFavoriteBusyKey(null);
    }
  };

  const refreshFare = async (r: Card) => {
    const key = `${r.origin}-${r.dest}-${r.date}`;
    setRefreshingKey(key);
    setRefreshMessage("");

    try {
      const result = await post<{
        status: string;
        retry_after_seconds?: number;
      }>("/api/refresh", {
        origin: r.origin,
        dest: r.dest,
        date: r.date,
      });

      if (result.status === "cooldown") {
        setRefreshMessage(
          `Try again in ${Math.ceil(
            (result.retry_after_seconds ?? 0) / 60
          )} minutes.`
        );
      } else if (result.status === "queued") {
        setRefreshMessage(
          `Fresh fare check queued for ${r.origin} → ${r.dest}.`
        );
      } else {
        setRefreshMessage("Refresh already running for this route.");
      }
    } catch (e) {
      setRefreshMessage(
        e instanceof Error ? e.message : "Refresh failed."
      );
    } finally {
      setRefreshingKey(null);
    }
  };

  useEffect(() => {
    load();
    loadFavorites();

    const t = setInterval(() => {
      load();
      loadFavorites();
    }, 60000);

    return () => clearInterval(t);
  }, [load, loadFavorites]);

  useLive((ev) => {
    if (ev.type === "fares_updated") load();
  });

  const rows = (routes ?? [])
    .filter((r) => r.days_ahead >= 0 && (!onlyAvailable || r.available))
    .sort(
      (a, b) =>
        (a.min_fare ?? Infinity) - (b.min_fare ?? Infinity)
    );

  return (
    <div className="wrap">
      <div className="page-header-bar">
        <div>
          <div className="eyebrow">ROUTE MONITOR</div>
          <h1>Live fares</h1>
          <p className="page-subtitle">
            Upcoming domestic route-date pairs sorted by lowest observed fare.
          </p>
        </div>

        <div className="row">
          <label className="row" style={{ gap: 6, fontSize: 13 }}>
            <input
              type="checkbox"
              checked={onlyAvailable}
              onChange={(e) => setOnlyAvailable(e.target.checked)}
            />
            Available fares only
          </label>

          <button type="button" className="secondary" onClick={load}>
            Refresh data
          </button>
        </div>
      </div>

      {error && (
        <div className="alert">
          <span>{error}</span>
          <button type="button" onClick={load}>
            Retry
          </button>
        </div>
      )}

      <section className="panel">
        {routes === null ? (
          <div className="table-empty">Loading routes…</div>
        ) : rows.length === 0 ? (
          <div className="table-empty">No routes match this view.</div>
        ) : (
          <>
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    <th>Route</th>
                    <th>Travel date</th>
                    <th>Window</th>
                    <th className="num">Lowest fare</th>
                    <th className="num">24h change</th>
                    <th>Cheapest source</th>
                    <th>Observed</th>
                    <th>Favourite</th>
                    <th>Refresh</th>
                  </tr>
                </thead>

                <tbody>
                  {rows.map((r) => {
                    const key = `${r.origin}-${r.dest}-${r.date}`;
                    const isRefreshing = refreshingKey === key;
                    const favourite = isFavorite(r);
                    const favoriteBusy = favoriteBusyKey === key;

                    return (
                      <tr key={key}>
                        <td>
                          <Link
                            href={`/route/${r.origin}/${r.dest}?date=${r.date}`}
                            className="table-route"
                          >
                            <span className="airport-badge route-from">
                              {r.origin}
                            </span>
                            <span className="table-route-arrow" aria-hidden="true">
                              →
                            </span>
                            <span className="airport-badge route-to">
                              {r.dest}
                            </span>
                          </Link>
                        </td>

                        <td>{r.date}</td>

                        <td className="muted">
                          {r.days_ahead === 0
                            ? "Today"
                            : `${r.days_ahead}d ahead`}
                        </td>

                        <td className="num table-fare">
                          {r.available ? inr(r.min_fare) : "—"}
                        </td>

                        <td className="num">
                          {r.change_24h_pct == null
                            ? "—"
                            : pct(r.change_24h_pct)}
                        </td>

                        <td>{r.cheapest_source || "—"}</td>

                        <td className="muted">
                          {ageText(r.run?.age_seconds) || "—"}
                        </td>

                        <td>
                          <button
                            type="button"
                            className="secondary"
                            onClick={() => toggleFavorite(r)}
                            disabled={favoriteBusy || favoriteBusyKey !== null}
                            title={
                              favourite
                                ? "Remove from favourites"
                                : "Add to favourites"
                            }
                            aria-label={
                              favourite
                                ? "Remove from favourites"
                                : "Add to favourites"
                            }
                          >
                            {favoriteBusy
                              ? "..."
                              : favourite
                                ? "★ Saved"
                                : "☆ Favourite"}
                          </button>
                        </td>

                        <td>
                          <button
                            type="button"
  className="secondary"
  onClick={() => refreshFare(r)}
  disabled={isRefreshing || refreshingKey !== null}
>
  {isRefreshing ? "Checking..." : "↻ Refresh"}
</button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {refreshMessage && (
              <p className="muted" style={{ padding: "10px 14px" }}>
                {refreshMessage}
              </p>
            )}

            {favoriteMessage && (
              <p className="muted" style={{ padding: "0 14px 10px" }}>
                {favoriteMessage}
              </p>
            )}
          </>
        )}
      </section>
    </div>
  );
}
