
"""
Scheduler: keeps tracked and favorite route/date pairs fresh
and records an AeroIndex point after each refresh cycle.

Jobs run one at a time because browser windows are resource-heavy.
A failed job never stops the scheduler loop.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from .analytics import Analytics
from .config import IST, Settings
from .orchestrator import Orchestrator
from .repo import Repo

log = logging.getLogger("scheduler")


class Scheduler:
    def __init__(
        self,
        repo: Repo,
        orchestrator: Orchestrator,
        analytics: Analytics,
        settings: Settings,
    ):
        self.repo = repo
        self.orchestrator = orchestrator
        self.analytics = analytics
        self.settings = settings
        self._task = None
        self._stop = asyncio.Event()

    def start(self):
        if self._task is None:
            self._task = asyncio.create_task(
                self._loop(), name="scheduler"
            )

    async def stop(self):
        self._stop.set()

        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    async def due_jobs(self, now=None) -> list:
        """
        Return overdue tracked and favorite route/date jobs.

        Each job is represented by:
        (origin, dest, travel_date)

        Duplicate route/date pairs are merged.
        """
        now = now or datetime.now(timezone.utc)
        today = datetime.now(IST).date()

        candidates = {}

        # 1. Existing recurring tracked routes
        for route in await self.repo.list_routes():
            for days in route["days_ahead"]:
                travel = today + timedelta(days=days)

                key = (
                    route["origin"].strip(),
                    route["dest"].strip(),
                    travel,
                )

                interval = route["refresh_minutes"]

                candidates[key] = min(
                    candidates.get(key, interval),
                    interval,
                )

        # 2. Exact favorite route/date pairs
        for fav in await self.repo.list_favorite_route_dates():
            travel = fav["travel_date"]

            # Do not scrape past travel dates.
            if travel < today:
                continue

            key = (
                fav["origin"].strip(),
                fav["dest"].strip(),
                travel,
            )

            interval = fav["refresh_minutes"]

            candidates[key] = min(
                candidates.get(key, interval),
                interval,
            )

        # 3. Check freshness, retry cooldown and running status
        due = []

        for (origin, dest, travel), refresh_minutes in candidates.items():
            good = await self.repo.latest_good_run(
                origin, dest, travel
            )

            last_try = await self.repo.last_attempt_at(
                origin, dest, travel
            )

            age_good = (
                (now - good["started_at"]).total_seconds()
                if good else float("inf")
            )

            age_try = (
                (now - last_try).total_seconds()
                if last_try else float("inf")
            )

            if (
                age_good >= refresh_minutes * 60
                and age_try >= self.settings.retry_minutes * 60
                and not self.orchestrator.is_running(
                    origin, dest, travel
                )
            ):
                due.append(
                    (age_good, origin, dest, travel)
                )

        due.sort(key=lambda item: -item[0])

        return [
            (origin, dest, travel)
            for _, origin, dest, travel in due
        ]

    async def run_cycle(self) -> int:
        jobs = await self.due_jobs()

        for origin, dest, travel in jobs:
            try:
                await self.orchestrator.run_job(
                    origin, dest, travel
                )
            except Exception:
                log.exception(
                    "scheduled job failed %s->%s %s",
                    origin, dest, travel,
                )

        if jobs:
            try:
                idx = await self.analytics.index(24)

                if idx["latest"] is not None:
                    await self.repo.save_index_point(
                        idx["latest"],
                        idx["n_series"],
                    )

            except Exception:
                log.exception("could not record index point")

        return len(jobs)

    async def _loop(self):
        log.info(
            "scheduler started (tick %ss)",
            self.settings.scheduler_tick_seconds,
        )

        while not self._stop.is_set():
            try:
                await self.run_cycle()

            except asyncio.CancelledError:
                raise

            except Exception:
                log.exception("scheduler cycle failed")

            try:
                await asyncio.wait_for(
                    self._stop.wait(),
                    timeout=self.settings.scheduler_tick_seconds,
                )

            except asyncio.TimeoutError:
                pass
