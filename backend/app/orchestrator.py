"""
Orchestrator: runs one fare job end to end.

    primary provider (scraper worker agents)
        -> validator            (drop bad rows, keep the reasons)
        -> fallback API         (only if too few valid rows came back)
        -> validator again
        -> Postgres             (run row + observations + rejected rows)
        -> event bus            (so browsers update live)

Guarantees:
  * identical concurrent jobs (same route+date) are coalesced into one run
  * only one scraper job runs at a time (each job opens real browser windows)
  * a failed job never hides older good data (latest-good-run queries ignore failed runs)
"""
import asyncio
import logging
from datetime import date, datetime, timezone
from typing import Optional

from .config import Settings
from .events import EventBus
from .providers.base import FareProvider, ProviderResult
from .repo import Repo
from .validator import validate_rows

log = logging.getLogger("orchestrator")


class Orchestrator:
    def __init__(self, repo: Repo, primary: FareProvider, fallback: Optional[FareProvider],
                 settings: Settings, bus: EventBus):
        self.repo = repo
        self.primary = primary
        self.fallback = fallback
        self.settings = settings
        self.bus = bus
        self._inflight: dict = {}
        self._scrape_lock = asyncio.Lock()
        self.pending = 0

    async def run_job(self, origin: str, dest: str, travel_date: date, on_event=None) -> dict:
        key = (origin, dest, travel_date)
        existing = self._inflight.get(key)
        if existing is not None:
            return await asyncio.shield(existing)  # coalesce with the job already running
        if self.pending >= self.settings.max_pending_jobs:
            raise RuntimeError("too many pending jobs; try again shortly")

        task = asyncio.ensure_future(self._execute(origin, dest, travel_date, on_event))
        self._inflight[key] = task
        self.pending += 1
        task.add_done_callback(lambda _t, k=key: (self._inflight.pop(k, None), self._dec()))
        return await asyncio.shield(task)

    def _dec(self):
        self.pending = max(0, self.pending - 1)

    def is_running(self, origin: str, dest: str, travel_date: date) -> bool:
        return (origin, dest, travel_date) in self._inflight

    async def request_refresh(self, origin: str, dest: str, travel_date: date, on_event=None) -> dict:
        """
        Public-facing refresh: refuses to scrape again within the cooldown window (protects the target
        sites and our own CPU from repeated clicks), otherwise runs/joins the job.
        Returns the run summary, or {"status": "cooldown", ...}.
        """
        if self.is_running(origin, dest, travel_date):
            return await self.run_job(origin, dest, travel_date, on_event)
        last = await self.repo.last_attempt_at(origin, dest, travel_date)
        if last is not None:
            age = (datetime.now(last.tzinfo) - last).total_seconds()
            if age < self.settings.refresh_cooldown_seconds:
                return {"status": "cooldown", "retry_after_seconds": int(self.settings.refresh_cooldown_seconds - age),
                        "origin": origin, "dest": dest, "date": travel_date.isoformat()}
        return await self.run_job(origin, dest, travel_date, on_event)

    async def _fetch_validate(self, provider: FareProvider, origin, dest, iso, baseline, on_event):
        try:
            res: ProviderResult = await provider.fetch(origin, dest, iso, on_event=on_event)
        except Exception as exc:  # providers should not raise, but never let one kill the job
            res = ProviderResult(provider=getattr(provider, "name", "unknown"),
                                 error=f"{type(exc).__name__}: {exc}"[:300])
        validation = validate_rows(res.rows, origin, dest, iso, baseline,
                                   allowed_sources=getattr(provider, "allowed_sources", None))
        return res, validation

    async def _execute(self, origin: str, dest: str, travel_date: date, on_event) -> dict:
        iso = travel_date.isoformat()
        run_id = await self.repo.create_run(origin, dest, travel_date)
        status, error = "failed", None
        accepted_rows: list = []
        providers_per_row: list = []
        rejected: list = []
        workers: list = []
        fallback_used = False
        try:
            baseline = await self.repo.recent_baseline(origin, dest, self.settings.demo_clause)

            async with self._scrape_lock:
                res, val = await self._fetch_validate(self.primary, origin, dest, iso, baseline, on_event)
            workers = res.workers
            accepted_rows += val.accepted
            providers_per_row += [res.provider] * len(val.accepted)
            rejected += val.rejected
            error = res.error
            log.info("primary %s %s->%s %s: %d accepted, %d rejected %s", res.provider, origin, dest, iso,
                     len(val.accepted), len(val.rejected), val.reasons())

            thin = len(accepted_rows) < self.settings.min_valid_rows or val.suspicious
            if thin and self.fallback is not None:
                if on_event:
                    on_event("primary data thin; trying fallback API")
                fb_res, fb_val = await self._fetch_validate(self.fallback, origin, dest, iso, baseline, on_event)
                fallback_used = bool(fb_val.accepted)
                accepted_rows += fb_val.accepted
                providers_per_row += [fb_res.provider] * len(fb_val.accepted)
                rejected += fb_val.rejected
                workers = workers + [{"source": f"fallback:{fb_res.provider}",
                                      "status": "ok" if fb_val.accepted else ("error" if fb_res.error else "empty"),
                                      "count": len(fb_val.accepted), "seconds": 0, "error": fb_res.error}]
                error = error or fb_res.error if not fb_val.accepted else error

            if not accepted_rows:
                status = "failed"
                error = error or "no valid fares returned"
            elif fallback_used or len(accepted_rows) < self.settings.min_valid_rows:
                status = "partial"
            else:
                status = "ok"

            if accepted_rows:
                await self.repo.save_observations(run_id, origin, dest, travel_date, accepted_rows, providers_per_row)
            await self.repo.save_rejected(run_id, rejected)
        except Exception as exc:
            log.exception("job failed %s->%s %s", origin, dest, iso)
            status, error = "failed", f"{type(exc).__name__}: {exc}"
        finally:
            await self.repo.finish_run(run_id, status, fallback_used, len(accepted_rows), len(rejected),
                                       workers, error)

        summary = {
            "run_id": str(run_id), "origin": origin, "dest": dest, "date": iso, "status": status,
            "fallback_used": fallback_used, "accepted": len(accepted_rows), "rejected": len(rejected),
            "min_fare": min((r["fare_inr"] for r in accepted_rows), default=None),
            "error": error, "finished_at": datetime.now(timezone.utc).isoformat(),
        }
        self.bus.publish({"type": "fares_updated", **summary})
        return summary
