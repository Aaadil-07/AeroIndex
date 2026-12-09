"""All SQL that reads/writes runs, observations and tracked routes."""
import uuid
from datetime import date, datetime, time, timezone
from typing import Optional

import asyncpg

from .validator import Baseline


def _t(hhmm: str) -> time:
    return time(int(hhmm[:2]), int(hhmm[3:]))


def _hhmm(t: time) -> str:
    return t.strftime("%H:%M")


class Repo:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    # ---------------- runs ----------------
    async def create_run(self, origin: str, dest: str, travel_date: date) -> uuid.UUID:
        run_id = uuid.uuid4()
        await self.pool.execute(
            "INSERT INTO scrape_runs (id, origin, dest, travel_date) VALUES ($1, $2, $3, $4)",
            run_id, origin, dest, travel_date)
        return run_id

    async def finish_run(self, run_id, status: str, fallback_used: bool, accepted: int, rejected: int,
                         workers: list, error: Optional[str] = None):
        await self.pool.execute(
            """UPDATE scrape_runs SET finished_at = now(), status = $2, fallback_used = $3,
                      accepted = $4, rejected = $5, workers = $6, error = $7 WHERE id = $1""",
            run_id, status, fallback_used, accepted, rejected, workers, (error or None) and error[:500])

    async def save_observations(self, run_id, origin: str, dest: str, travel_date: date,
                                rows: list, provider_by_row: list):
        """rows: validated dicts; provider_by_row: provider name for each row (same order)."""
        now = datetime.now(timezone.utc)
        records = [
            (run_id, now, origin, dest, travel_date, r["source"], prov, r["flight_no"],
             _t(r["departure"]), _t(r["arrival"]), r["fare_inr"], r["raw_summary"])
            for r, prov in zip(rows, provider_by_row)
        ]
        if not records:
            return
        async with self.pool.acquire() as conn:
            await conn.executemany(
                """INSERT INTO fare_observations
                   (run_id, observed_at, origin, dest, travel_date, source, provider, flight_no,
                    departure, arrival, fare_inr, raw_summary)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)""", records)

    async def save_rejected(self, run_id, rejected: list):
        if not rejected:
            return
        async with self.pool.acquire() as conn:
            await conn.executemany(
                "INSERT INTO rejected_observations (run_id, reason, payload) VALUES ($1, $2, $3)",
                [(run_id, r["reason"][:200], r["row"]) for r in rejected[:200]])

    async def recent_baseline(self, origin: str, dest: str, demo_clause: str) -> Optional[Baseline]:
        """Median fare of this route over the last 72h (any travel date) for the outlier test."""
        row = await self.pool.fetchrow(
            f"""SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY f.fare_inr) AS med, count(*) AS n
                FROM fare_observations f
                WHERE f.origin = $1 AND f.dest = $2 AND f.observed_at > now() - interval '72 hours'
                  AND {demo_clause}""", origin, dest)
        if not row or not row["n"]:
            return None
        return Baseline(median=float(row["med"]), samples=int(row["n"]))

    # ---------------- reads ----------------
    async def latest_good_run(self, origin: str, dest: str, travel_date: date):
        return await self.pool.fetchrow(
            """SELECT * FROM scrape_runs
               WHERE origin = $1 AND dest = $2 AND travel_date = $3 AND status IN ('ok', 'partial')
               ORDER BY started_at DESC LIMIT 1""", origin, dest, travel_date)

    async def last_attempt_at(self, origin: str, dest: str, travel_date: date) -> Optional[datetime]:
        return await self.pool.fetchval(
            "SELECT max(started_at) FROM scrape_runs WHERE origin=$1 AND dest=$2 AND travel_date=$3",
            origin, dest, travel_date)

    async def fares_for_run(self, run_id, demo_clause: str = "f.provider <> 'demo'") -> list:
        rows = await self.pool.fetch(
            f"""SELECT f.source, f.provider, f.flight_no, f.departure, f.arrival, f.fare_inr, f.observed_at
                FROM fare_observations f WHERE f.run_id = $1 AND {demo_clause}
                ORDER BY f.fare_inr, f.departure""", run_id)
        return [{
            "source": r["source"], "provider": r["provider"], "flight": r["flight_no"],
            "departure": _hhmm(r["departure"]), "arrival": _hhmm(r["arrival"]),
            "fare_inr": r["fare_inr"], "observed_at": r["observed_at"].isoformat(),
        } for r in rows]

    # ---------------- tracked routes ----------------
    async def list_routes(self, only_active: bool = True) -> list:
        rows = await self.pool.fetch(
            "SELECT * FROM tracked_routes " + ("WHERE active " if only_active else "") + "ORDER BY id")
        return [dict(r) for r in rows]
    async def list_discovered_routes(self) -> list:
        rows = await self.pool.fetch(
        """
        SELECT
            h.origin,
            h.dest,
            COALESCE(t.active, FALSE) AS active,
            COALESCE(t.days_ahead, ARRAY[]::integer[]) AS days_ahead,
            t.refresh_minutes,
            MAX(h.started_at) AS last_crawled
        FROM scrape_runs h
        JOIN fare_observations f ON f.run_id = h.id
        LEFT JOIN tracked_routes t
            ON t.origin = h.origin AND t.dest = h.dest
        WHERE h.status IN ('ok', 'partial')
        GROUP BY h.origin, h.dest, t.active, t.days_ahead, t.refresh_minutes
        ORDER BY last_crawled DESC
        """
    )
        return [dict(r) for r in rows]
    
    async def list_overview_dates(self) -> list:
        rows = await self.pool.fetch(
        """
        SELECT DISTINCT
            h.origin,
            h.dest,
            h.travel_date,
            (h.travel_date - CURRENT_DATE)::int AS days_ahead
        FROM scrape_runs h
        JOIN fare_observations f ON f.run_id = h.id
        WHERE h.status IN ('ok', 'partial')
        ORDER BY h.travel_date DESC
        """
    )
        return [dict(r) for r in rows]
    async def upsert_route(self, origin: str, dest: str, days_ahead: list, refresh_minutes: int) -> dict:
        row = await self.pool.fetchrow(
            """INSERT INTO tracked_routes (origin, dest, days_ahead, refresh_minutes)
               VALUES ($1, $2, $3, $4)
               ON CONFLICT (origin, dest) DO UPDATE
                 SET days_ahead = EXCLUDED.days_ahead, refresh_minutes = EXCLUDED.refresh_minutes, active = TRUE
               RETURNING *""", origin, dest, days_ahead, refresh_minutes)
        return dict(row)

    async def deactivate_route(self, origin: str, dest: str) -> bool:
        res = await self.pool.execute(
            "UPDATE tracked_routes SET active = FALSE WHERE origin = $1 AND dest = $2 AND active", origin, dest)
        return res.endswith("1")


        # ---------------- favorite route dates ----------------
    async def list_favorite_route_dates(self, only_active: bool = True) -> list:
        query = """
            SELECT * FROM favorite_route_dates
        """
        if only_active:
            query += " WHERE active = TRUE"
        query += " ORDER BY travel_date, origin, dest"

        rows = await self.pool.fetch(query)
        return [dict(r) for r in rows]

    async def favorite_route_date(
        self, origin: str, dest: str, travel_date: date
    ) -> dict:
        row = await self.pool.fetchrow(
            """
            INSERT INTO favorite_route_dates (origin, dest, travel_date)
            VALUES ($1, $2, $3)
            ON CONFLICT (origin, dest, travel_date)
            DO UPDATE SET active = TRUE
            RETURNING *
            """,
            origin.upper(), dest.upper(), travel_date
        )
        return dict(row)

    async def unfavorite_route_date(
        self, origin: str, dest: str, travel_date: date
    ) -> bool:
        result = await self.pool.execute(
            """
            UPDATE favorite_route_dates
            SET active = FALSE
            WHERE origin = $1 AND dest = $2
              AND travel_date = $3 AND active = TRUE
            """,
            origin.upper(), dest.upper(), travel_date
        )
        return result.endswith("1")
    # ---------------- index points ----------------
    async def save_index_point(self, value: float, n_routes: int):
        await self.pool.execute(
            """INSERT INTO index_points (ts, value, n_routes) VALUES (date_trunc('minute', now()), $1, $2)
               ON CONFLICT (ts) DO UPDATE SET value = EXCLUDED.value, n_routes = EXCLUDED.n_routes""",
            value, n_routes)
