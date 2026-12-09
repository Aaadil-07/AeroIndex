"""
Worker agents for the flight fare search.

One worker = one source (Air India Direct, IndiGo, MakeMyTrip, ...), each running in its own browser and
profile. A coordinator (`search_flights`) fans the sources out in parallel, enforces a per-worker timeout
and a concurrency limit, merges the rows and reports a status for every worker, so a slow or blocked
site never stalls or breaks the whole search.
"""
import asyncio
import json
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Optional

from .agent import FlightFareAgent, logger

ALL_SOURCES = list(FlightFareAgent.SOURCE_METHODS)
CACHE_FILE = Path(__file__).resolve().parent / "fare_cache.json"
CACHE_TTL_SECONDS = 15 * 60


@dataclass
class WorkerReport:
    source: str
    status: str = "pending"  # ok | empty | timeout | error
    count: int = 0
    seconds: float = 0.0
    error: Optional[str] = None
    rows: list = field(default_factory=list, repr=False)

    def public(self) -> dict:
        d = asdict(self)
        d.pop("rows", None)
        return d


def _load_cache() -> dict:
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cache(cache: dict) -> None:
    try:
        CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        logger.debug(f"Cache write failed: {exc}")


async def _run_worker(agent, source, sem, timeout, headless, on_event) -> WorkerReport:
    rep = WorkerReport(source=source)
    async with sem:  # concurrency limit: each worker opens a real browser window
        start = time.monotonic()
        if on_event:
            on_event(f"worker started: {source}")
        try:
            rep.rows = await asyncio.wait_for(agent.run_source(source, headless=headless), timeout=timeout)
            rep.count = len(rep.rows)
            rep.status = "ok" if rep.rows else "empty"
        except asyncio.TimeoutError:
            rep.status, rep.error = "timeout", f"no result within {timeout:.0f}s"
        except Exception as exc:  # one worker failing must never take the others down
            rep.status, rep.error = "error", f"{type(exc).__name__}: {exc}"[:300]
        rep.seconds = round(time.monotonic() - start, 1)
        if on_event:
            on_event(f"worker finished: {source} -> {rep.status} ({rep.count} fares, {rep.seconds}s)")
    return rep


async def search_flights(
    origin: str,
    dest: str,
    date_iso: str,
    sources=None,
    max_concurrent: int = 5,
    timeout: float = 240.0,
    headless: bool = False,
    use_cache: bool = True,
    on_event=None,
) -> dict:
    """
    Run one worker per source in parallel and merge the results.
    Returns {"route", "date", "rows" (sorted by fare), "workers" [status dicts], "cached": bool}.
    """
    agent = FlightFareAgent(origin=origin, dest=dest, date_iso=date_iso)
    chosen = [s for s in (sources or ALL_SOURCES) if s in FlightFareAgent.SOURCE_METHODS]
    if not chosen:
        raise ValueError(f"No valid sources. Choose from {ALL_SOURCES}")

    key = f"{agent.origin}-{agent.dest}-{agent.iso_date}"
    cache = _load_cache() if use_cache else {}
    hit = cache.get(key)
    if hit and time.time() - hit["ts"] < CACHE_TTL_SECONDS and set(chosen) <= set(hit["sources"]):
        rows = [r for r in hit["rows"] if r["Source"] in chosen]
        return {"route": f"{agent.origin}->{agent.dest}", "date": agent.iso_date, "rows": rows,
                "workers": hit["workers"], "cached": True}

    sem = asyncio.Semaphore(max(1, max_concurrent))
    reports = await asyncio.gather(
        *(_run_worker(agent, s, sem, timeout, headless, on_event) for s in chosen)
    )

    rows = sorted((r for rep in reports for r in rep.rows), key=lambda r: r["Fare_INR"])
    result = {
        "route": f"{agent.origin}->{agent.dest}",
        "date": agent.iso_date,
        "rows": rows,
        "workers": [rep.public() for rep in reports],
        "cached": False,
    }
    if use_cache and rows:
        cache[key] = {"ts": time.time(), "sources": chosen, "rows": rows, "workers": result["workers"]}
        # drop expired entries so the file doesn't grow forever
        cache = {k: v for k, v in cache.items() if time.time() - v["ts"] < CACHE_TTL_SECONDS}
        _save_cache(cache)
    return result
