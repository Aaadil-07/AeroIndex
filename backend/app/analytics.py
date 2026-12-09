"""
Read-side analytics over validated fares.

AeroIndex definition (Laspeyres price index)
--------------------------------------------
Basket item i = a series (origin, dest, days_ahead), e.g. DEL->BOM departing 7 days after the observation.
Using days_ahead (not a fixed travel date) keeps the lead time constant, so fares rising as departure nears
do not move the index.

Per item, fixed once its first 24h of history exist (the base period):
    p0_i = median of the cheapest fare per run          (base price)
    q0_i = median number of distinct flights per run    (base quantity / weight; proxy for capacity)
Per hour t, with p_i,t = average cheapest fare of item i in that hour (last observation carried forward
for up to 6h so a missed scrape does not change the basket):
    Index_t = 100 * SUM_i( p_i,t * q0_i ) / SUM_i( p0_i * q0_i )
Quantities stay at base-period levels, so only price changes move the index. 100 = fares at base level.
Items without a base period yet are excluded until they have one.
"""
import statistics
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import asyncpg

from .config import IST, Settings
from .repo import Repo

DEPARTURE_WINDOWS = [("Early morning (00-06)", 0, 6), ("Morning (06-12)", 6, 12),
                     ("Afternoon (12-18)", 12, 18), ("Evening (18-24)", 18, 24)]


def _iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat()


def _slope_pct_per_hour(points: list) -> Optional[float]:
    """Least-squares slope of cheapest fare vs time, as % of the mean fare per hour."""
    if len(points) < 3:
        return None
    t0 = points[0]["_ts"]
    xs = [(p["_ts"] - t0).total_seconds() / 3600 for p in points]
    ys = [p["min"] for p in points]
    if xs[-1] - xs[0] < 2:
        return None
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    denom = sum((x - mx) ** 2 for x in xs)
    if denom == 0 or my == 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
    return slope / my * 100


class Analytics:
    def __init__(self, pool: asyncpg.Pool, repo: Repo, settings: Settings):
        self.pool, self.repo, self.settings = pool, repo, settings

    # ---------------- intraday history ----------------
    async def intraday(self, origin: str, dest: str, travel_date: date, hours: int = 24) -> dict:
        hours = max(1, min(int(hours), 24 * 30))
        demo = self.settings.demo_clause
        rows = await self.pool.fetch(
            f"""SELECT r.id, r.started_at AS ts, r.fallback_used,
                       min(f.fare_inr) AS min_fare,
                       percentile_cont(0.5) WITHIN GROUP (ORDER BY f.fare_inr) AS median_fare,
                       max(f.fare_inr) AS max_fare, count(*) AS n
                FROM scrape_runs r JOIN fare_observations f ON f.run_id = r.id
                WHERE r.origin = $1 AND r.dest = $2 AND r.travel_date = $3
                  AND r.status IN ('ok', 'partial') AND r.started_at > now() - make_interval(hours => $4)
                  AND {demo}
                GROUP BY r.id ORDER BY r.started_at""", origin, dest, travel_date, hours)
        per_source = await self.pool.fetch(
            f"""SELECT r.started_at AS ts, f.source, min(f.fare_inr) AS min_fare
                FROM scrape_runs r JOIN fare_observations f ON f.run_id = r.id
                WHERE r.origin = $1 AND r.dest = $2 AND r.travel_date = $3
                  AND r.status IN ('ok', 'partial') AND r.started_at > now() - make_interval(hours => $4)
                  AND {demo}
                GROUP BY r.id, f.source ORDER BY r.started_at""", origin, dest, travel_date, hours)
        by_source: dict = {}
        for r in per_source:
            by_source.setdefault(r["source"], []).append({"ts": _iso(r["ts"]), "min": r["min_fare"]})
        return {
            "origin": origin, "dest": dest, "date": travel_date.isoformat(), "hours": hours,
            "series": [{"ts": _iso(r["ts"]), "min": r["min_fare"], "median": round(float(r["median_fare"])),
                        "max": r["max_fare"], "n": r["n"], "fallback": r["fallback_used"]} for r in rows],
            "by_source": by_source,
        }

    # ---------------- latest fares ----------------
    async def latest(self, origin: str, dest: str, travel_date: date) -> dict:
        run = await self.repo.latest_good_run(origin, dest, travel_date)
        if not run:
            return {"origin": origin, "dest": dest, "date": travel_date.isoformat(), "available": False,
                    "fares": [], "run": None, "workers": []}
        fares = await self.repo.fares_for_run(run["id"], self.settings.demo_clause)
        age = (datetime.now(timezone.utc) - run["started_at"]).total_seconds()
        return {
            "origin": origin, "dest": dest, "date": travel_date.isoformat(), "available": bool(fares),
            "run": {"id": str(run["id"]), "started_at": _iso(run["started_at"]), "status": run["status"],
                    "fallback_used": run["fallback_used"], "age_seconds": int(age),
                    "stale": age > self.settings.stale_after_minutes * 60},
            "fares": fares, "workers": run["workers"],
        }

    # ---------------- per-route analysis ----------------
    async def analysis(self, origin: str, dest: str, travel_date: date) -> dict:
        snap = await self.latest(origin, dest, travel_date)
        if not snap["available"]:
            return {"origin": origin, "dest": dest, "date": travel_date.isoformat(), "available": False}
        fares = snap["fares"]
        hist = await self.intraday(origin, dest, travel_date, 24)
        series = hist["series"]
        for p in series:
            p["_ts"] = datetime.fromisoformat(p["ts"])

        latest_min = fares[0]["fare_inr"]
        median = statistics.median(f["fare_inr"] for f in fares)

        per_source: dict = {}
        for f in fares:
            per_source.setdefault(f["source"], f["fare_inr"])  # fares are sorted ascending
        windows = []
        for label, lo, hi in DEPARTURE_WINDOWS:
            in_win = [f for f in fares if lo <= int(f["departure"][:2]) < hi]
            windows.append({"window": label, "cheapest": min((f["fare_inr"] for f in in_win), default=None),
                            "flights": len(in_win)})

        mins = [p["min"] for p in series]
        low, high = (min(mins), max(mins)) if mins else (latest_min, latest_min)
        span_h = (series[-1]["_ts"] - series[0]["_ts"]).total_seconds() / 3600 if len(series) > 1 else 0
        change_pct = None
        if len(series) >= 2 and span_h >= 3 and series[0]["min"]:
            change_pct = round((latest_min - series[0]["min"]) / series[0]["min"] * 100, 1)
        volatility = None
        if len(mins) >= 3 and statistics.fmean(mins) > 0:
            volatility = round(statistics.pstdev(mins) / statistics.fmean(mins) * 100, 1)
        slope = _slope_pct_per_hour(series)
        trend = None if slope is None else ("rising" if slope > 0.5 else "falling" if slope < -0.5 else "stable")
        position = round((latest_min - low) / (high - low), 2) if high > low else None

        fb_share = round(sum(1 for p in series if p["fallback"]) / len(series), 2) if series else 0
        return {
            "origin": origin, "dest": dest, "date": travel_date.isoformat(), "available": True,
            "latest_min": latest_min, "latest_median": round(median),
            "cheapest": fares[0],
            "per_source_min": [{"source": s, "min": v} for s, v in sorted(per_source.items(), key=lambda kv: kv[1])],
            "departure_windows": windows,
            "window_24h": {"low": low, "high": high, "span_hours": round(span_h, 1), "runs": len(series)},
            "change_since_window_start_pct": change_pct,
            "volatility_pct": volatility,
            "trend": trend, "trend_pct_per_hour": None if slope is None else round(slope, 2),
            "position_in_24h_range": position,   # 0 = at the 24h low, 1 = at the 24h high
            "run": snap["run"], "fallback_share_24h": fb_share,
        }

    # ---------------- dashboard cards ----------------
    async def _card(self, origin: str, dest: str, travel_date: date, days_ahead: int) -> dict:
        snap = await self.latest(origin, dest, travel_date)
        card = {"origin": origin, "dest": dest, "date": travel_date.isoformat(), "days_ahead": days_ahead,
                "available": snap["available"]}
        if not snap["available"]:
            return card
        hist = await self.intraday(origin, dest, travel_date, 24)
        series = hist["series"]
        fares = snap["fares"]
        change = None
        if len(series) >= 2 and series[0]["min"]:
            t0 = datetime.fromisoformat(series[0]["ts"])
            t1 = datetime.fromisoformat(series[-1]["ts"])
            if (t1 - t0).total_seconds() >= 3 * 3600:
                change = round((fares[0]["fare_inr"] - series[0]["min"]) / series[0]["min"] * 100, 1)
        card.update({
            "min_fare": fares[0]["fare_inr"], "median_fare": round(statistics.median(f["fare_inr"] for f in fares)),
            "cheapest_source": fares[0]["source"], "cheapest_flight": fares[0]["flight"],
            "change_24h_pct": change, "run": snap["run"],
            "sparkline": [{"ts": p["ts"], "min": p["min"]} for p in series[-48:]],
        })
        return card

    async def overview(self) -> list:
        import asyncio
        routes = await self.repo.list_overview_dates()
        jobs = [
        self._card(r["origin"], r["dest"], r["travel_date"], r["days_ahead"])
        for r in routes
    ]
        return list(await asyncio.gather(*jobs)) if jobs else []

    # ---------------- AeroIndex (Laspeyres) ----------------
    LOCF_HOURS = 6  # carry an item's last price forward this long when a bucket has no run for it

    async def index(self, hours: int = 72) -> dict:
        hours = max(1, min(int(hours), 24 * 90))
        demo = self.settings.demo_clause
        rows = await self.pool.fetch(
            f"""WITH run_stats AS (
                    SELECT r.origin, r.dest,
                           (r.travel_date - (r.started_at AT TIME ZONE 'Asia/Kolkata')::date) AS days_ahead,
                           r.started_at AS ts, min(f.fare_inr) AS min_fare,
                           count(DISTINCT f.flight_no || '|' || f.departure::text) AS n_flights
                    FROM scrape_runs r JOIN fare_observations f ON f.run_id = r.id
                    WHERE r.status IN ('ok', 'partial') AND {demo}
                    GROUP BY r.id),
                first_ts AS (
                    SELECT origin, dest, days_ahead, min(ts) AS t0 FROM run_stats GROUP BY 1, 2, 3),
                base AS (
                    SELECT rs.origin, rs.dest, rs.days_ahead,
                           percentile_cont(0.5) WITHIN GROUP (ORDER BY rs.min_fare) AS p0,
                           percentile_cont(0.5) WITHIN GROUP (ORDER BY rs.n_flights) AS q0
                    FROM run_stats rs JOIN first_ts ft USING (origin, dest, days_ahead)
                    WHERE rs.ts < ft.t0 + interval '24 hours' GROUP BY 1, 2, 3)
                SELECT date_trunc('hour', rs.ts) AS bucket, rs.origin, rs.dest, rs.days_ahead,
                       avg(rs.min_fare)::float AS p, b.p0::float AS p0, b.q0::float AS q0
                FROM run_stats rs JOIN base b USING (origin, dest, days_ahead)
                WHERE rs.ts > now() - make_interval(hours => $1)
                GROUP BY 1, 2, 3, 4, b.p0, b.q0 ORDER BY 1""", hours + self.LOCF_HOURS)

        items: dict = {}   # (o, d, days) -> {"p0", "q0", "obs": {bucket: price}}
        for r in rows:
            if not r["p0"] or r["p0"] <= 0 or not r["q0"] or r["q0"] <= 0:
                continue
            it = items.setdefault((r["origin"], r["dest"], r["days_ahead"]),
                                  {"p0": r["p0"], "q0": r["q0"], "obs": {}})
            it["obs"][r["bucket"]] = r["p"]

        cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
        buckets = sorted({b for it in items.values() for b in it["obs"] if b >= cutoff - timedelta(hours=1)})
        series = []
        for b in buckets:
            num = den = 0.0
            n = 0
            for it in items.values():
                seen = [t for t in it["obs"] if t <= b and (b - t) <= timedelta(hours=self.LOCF_HOURS)]
                if not seen:
                    continue
                p = it["obs"][max(seen)]
                num += p * it["q0"]
                den += it["p0"] * it["q0"]
                n += 1
            if n and den > 0:
                series.append({"ts": _iso(b), "value": round(100 * num / den, 2), "n": n})

        total_q = sum(it["q0"] for it in items.values())
        weights = sorted(
            ({"origin": o, "dest": d, "days_ahead": days, "base_price": round(it["p0"]),
              "weight": round(it["q0"], 1), "share_pct": round(100 * it["q0"] * it["p0"] / sum(
                  i["q0"] * i["p0"] for i in items.values()), 1)}
             for (o, d, days), it in items.items()), key=lambda w: -w["share_pct"])
        out = {"hours": hours, "method": "laspeyres", "series": series, "latest": None, "change_pct": None,
               "n_series": 0, "weights": weights if total_q else [],
               "definition": ("Laspeyres index: 100 = fares at their base level (first 24h of each route/days-ahead "
                              "series), weighted by the number of flights each series had in its base period.")}
        if series:
            out["latest"], out["n_series"] = series[-1]["value"], series[-1]["n"]
            first = series[0]
            span = (datetime.fromisoformat(series[-1]["ts"]) - datetime.fromisoformat(first["ts"])).total_seconds()
            if span >= 3 * 3600 and first["value"]:
                out["change_pct"] = round((series[-1]["value"] - first["value"]) / first["value"] * 100, 2)
        return out
