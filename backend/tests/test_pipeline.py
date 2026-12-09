import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest

from app.analytics import Analytics
from app.config import IST
from app.events import EventBus
from app.orchestrator import Orchestrator
from app.providers.api_fallback import ApiFareProvider, build_fallback
from app.providers.base import ProviderResult
from app.repo import Repo
from app.scheduler import Scheduler
from tests.conftest import good_row, make_settings

TRAVEL = datetime.now(IST).date() + timedelta(days=7)
ISO = TRAVEL.isoformat()


class FakePrimary:
    name = "scraper"
    allowed_sources = {"IndiGo", "MakeMyTrip", "Skyscanner", "Air India Direct", "Air India Express"}

    def __init__(self, rows=None, error=None, delay=0):
        self.rows, self.error, self.delay, self.calls = rows or [], error, delay, 0

    async def fetch(self, origin, dest, date_iso, on_event=None):
        self.calls += 1
        await asyncio.sleep(self.delay)
        rows = [{**r, "Route": f"{origin}->{dest}", "Date": date_iso} for r in self.rows]
        return ProviderResult("scraper", rows=rows, workers=[{"source": "IndiGo", "status": "ok"}], error=self.error)


class FakeApi(ApiFareProvider):
    name = "api"

    def __init__(self, rows):
        self.rows, self.calls = rows, 0

    async def search(self, origin, dest, date_iso):
        self.calls += 1
        return [{**r, "Route": f"{origin}->{dest}", "Date": date_iso} for r in self.rows]


def rows(n=4, base=4000):
    return [good_row(flight=f"6E{100 + i}", dep=f"{6 + i:02d}:00", arr=f"{8 + i:02d}:10", fare=base + i * 100) for i in range(n)]


def build(pool, primary, fallback=None, **kw):
    s = make_settings(**kw)
    repo, bus = Repo(pool), EventBus()
    orch = Orchestrator(repo, primary, fallback, s, bus)
    return s, repo, bus, orch, Analytics(pool, repo, s)


async def test_happy_path_persists_and_publishes(pool):
    s, repo, bus, orch, an = build(pool, FakePrimary(rows()))
    q = bus.subscribe()
    out = await orch.run_job("DEL", "BOM", TRAVEL)
    assert out["status"] == "ok" and out["accepted"] == 4 and out["min_fare"] == 4000 and not out["fallback_used"]
    assert '"fares_updated"' in q.get_nowait()
    snap = await an.latest("DEL", "BOM", TRAVEL)
    assert snap["available"] and [f["fare_inr"] for f in snap["fares"]] == [4000, 4100, 4200, 4300]
    assert snap["run"]["status"] == "ok" and not snap["run"]["stale"]


async def test_bad_rows_rejected_and_stored_for_debug(pool):
    bad = rows(4) + [good_row(fare=50), good_row(flight="NOPE!")]
    s, repo, bus, orch, an = build(pool, FakePrimary(bad))
    out = await orch.run_job("DEL", "BOM", TRAVEL)
    assert out["accepted"] == 4 and out["rejected"] == 2
    assert await pool.fetchval("SELECT count(*) FROM rejected_observations") == 2


async def test_fallback_used_when_primary_thin(pool):
    api = FakeApi(rows(4, base=5000))
    s, repo, bus, orch, an = build(pool, FakePrimary([]), api)
    out = await orch.run_job("DEL", "BOM", TRAVEL)
    assert out["status"] == "partial" and out["fallback_used"] and api.calls == 1
    snap = await an.latest("DEL", "BOM", TRAVEL)
    assert {f["provider"] for f in snap["fares"]} == {"api"} and snap["run"]["fallback_used"]


async def test_fallback_not_called_when_primary_good(pool):
    api = FakeApi(rows())
    s, repo, bus, orch, an = build(pool, FakePrimary(rows()), api)
    await orch.run_job("DEL", "BOM", TRAVEL)
    assert api.calls == 0


async def test_total_failure_recorded_and_old_data_kept(pool):
    s, repo, bus, orch, an = build(pool, FakePrimary(rows()))
    await orch.run_job("DEL", "BOM", TRAVEL)
    orch.primary = FakePrimary([], error="RuntimeError: blocked")
    out = await orch.run_job("DEL", "BOM", TRAVEL)
    assert out["status"] == "failed" and "blocked" in out["error"]
    snap = await an.latest("DEL", "BOM", TRAVEL)            # still serves the previous good run
    assert snap["available"] and len(snap["fares"]) == 4


async def test_concurrent_identical_jobs_coalesce(pool):
    p = FakePrimary(rows(), delay=0.3)
    s, repo, bus, orch, an = build(pool, p)
    a, b = await asyncio.gather(orch.run_job("DEL", "BOM", TRAVEL), orch.run_job("DEL", "BOM", TRAVEL))
    assert p.calls == 1 and a["run_id"] == b["run_id"]
    assert await pool.fetchval("SELECT count(*) FROM scrape_runs") == 1


async def test_refresh_cooldown(pool):
    s, repo, bus, orch, an = build(pool, FakePrimary(rows()))
    await orch.request_refresh("DEL", "BOM", TRAVEL)
    out = await orch.request_refresh("DEL", "BOM", TRAVEL)
    assert out["status"] == "cooldown" and 0 < out["retry_after_seconds"] <= 120


async def test_demo_rows_hidden_unless_demo_mode(pool):
    s, repo, bus, orch, an = build(pool, FakePrimary([]), build_fallback("demo", True))
    out = await orch.run_job("DEL", "BOM", TRAVEL)
    assert out["accepted"] > 0
    assert not (await an.latest("DEL", "BOM", TRAVEL))["available"]       # hidden
    an_demo = Analytics(pool, repo, make_settings(demo_mode=True))
    assert (await an_demo.latest("DEL", "BOM", TRAVEL))["available"]
    with pytest.raises(ValueError):
        build_fallback("demo", False)


async def test_intraday_and_analysis(pool):
    s, repo, bus, orch, an = build(pool, FakePrimary(rows()))
    now = datetime.now(timezone.utc)
    # seed 8 hourly runs with rising fares via direct inserts
    for i in range(8):
        rid = await repo.create_run("DEL", "BOM", TRAVEL)
        ts = now - timedelta(hours=7 - i)
        await pool.execute("UPDATE scrape_runs SET started_at=$2, finished_at=$2, status='ok' WHERE id=$1", rid, ts)
        await pool.execute(
            """INSERT INTO fare_observations (run_id, observed_at, origin, dest, travel_date, source, provider,
               flight_no, departure, arrival, fare_inr) VALUES
               ($1,$2,'DEL','BOM',$3,'IndiGo','scraper','6E1','06:00','08:00',$4),
               ($1,$2,'DEL','BOM',$3,'MakeMyTrip','scraper','AI2','19:00','21:00',$5)""",
            rid, ts, TRAVEL, 4000 + i * 150, 4600 + i * 150)
    h = await an.intraday("DEL", "BOM", TRAVEL, 24)
    assert len(h["series"]) == 8 and h["series"][0]["min"] == 4000 and set(h["by_source"]) == {"IndiGo", "MakeMyTrip"}
    a = await an.analysis("DEL", "BOM", TRAVEL)
    assert a["trend"] == "rising" and a["latest_min"] == 5050 and a["change_since_window_start_pct"] > 20
    assert a["position_in_24h_range"] == 1.0 and a["per_source_min"][0]["source"] == "IndiGo"
    wins = {w["window"]: w for w in a["departure_windows"]}
    assert wins["Early morning (00-06)"]["flights"] == 0 and wins["Morning (06-12)"]["cheapest"] == 5050
    assert wins["Evening (18-24)"]["cheapest"] == 5650


async def seed_run(pool, repo, origin, dest, ts, fares, days=7):
    """One 'ok' run at time ts for travel date = (IST date of ts) + days; fares = [(flight_no, dep, fare)]."""
    travel = ts.astimezone(IST).date() + timedelta(days=days)
    rid = await repo.create_run(origin, dest, travel)
    await pool.execute("UPDATE scrape_runs SET started_at=$2, finished_at=$2, status='ok' WHERE id=$1", rid, ts)
    for flight, dep, fare in fares:
        await pool.execute(
            """INSERT INTO fare_observations (run_id, observed_at, origin, dest, travel_date, source, provider,
               flight_no, departure, arrival, fare_inr) VALUES ($1,$2,$3,$4,$5,'IndiGo','scraper',$6,$7,'23:00',$8)""",
            rid, ts, origin, dest, travel, flight, datetime.strptime(dep, "%H:%M").time(), fare)


async def test_laspeyres_index_is_weighted_by_base_flight_counts(pool):
    s, repo, bus, orch, an = build(pool, FakePrimary(rows()))
    now = datetime.now(timezone.utc)
    base_ts, cur_ts = now - timedelta(hours=31), now - timedelta(minutes=30)
    # Series A (DEL->BOM): 4 flights, base cheapest 4000 -> 4400 now (+10%)
    await seed_run(pool, repo, "DEL", "BOM", base_ts, [(f"6E{i}", f"0{i}:00", 4000 + i * 100) for i in range(4)])
    await seed_run(pool, repo, "DEL", "BOM", cur_ts, [(f"6E{i}", f"0{i}:00", 4400 + i * 100) for i in range(4)])
    # Series B (BLR->HYD): 1 flight, base 3000 -> 4500 now (+50%)
    await seed_run(pool, repo, "BLR", "HYD", base_ts, [("6E9", "05:00", 3000)])
    await seed_run(pool, repo, "BLR", "HYD", cur_ts, [("6E9", "05:00", 4500)])

    idx = await an.index(24)
    # Laspeyres: 100 * (4400*4 + 4500*1) / (4000*4 + 3000*1) = 116.32   (an equal-weight mean of ratios would be 130)
    assert idx["method"] == "laspeyres" and idx["n_series"] == 2
    assert [p["value"] for p in idx["series"]] == [116.32]
    w = {(x["origin"], x["dest"]): x for x in idx["weights"]}
    assert w[("DEL", "BOM")]["weight"] == 4 and w[("BLR", "HYD")]["weight"] == 1
    assert w[("DEL", "BOM")]["base_price"] == 4000 and abs(sum(x["share_pct"] for x in idx["weights"]) - 100) < 0.2


async def test_index_excludes_nothing_wrongly_and_is_100_at_base(pool):
    s, repo, bus, orch, an = build(pool, FakePrimary(rows()))
    now = datetime.now(timezone.utc)
    await seed_run(pool, repo, "DEL", "BOM", now - timedelta(hours=1), [("6E1", "06:00", 4000), ("6E2", "08:00", 4200)])
    idx = await an.index(24)
    assert idx["latest"] == 100.0 and idx["n_series"] == 1 and idx["change_pct"] is None


async def test_index_carries_last_price_forward_for_a_missed_scrape(pool):
    s, repo, bus, orch, an = build(pool, FakePrimary(rows()))
    now = datetime.now(timezone.utc).replace(minute=30, second=0, microsecond=0)
    # A has runs in 3 consecutive hours; B only in the first of them (+20%), then misses two hours
    for k, fareA in enumerate([4000, 4000, 4000]):
        await seed_run(pool, repo, "DEL", "BOM", now - timedelta(hours=3 - k), [("6E1", "06:00", fareA)])
    await seed_run(pool, repo, "BLR", "HYD", now - timedelta(hours=3), [("6E9", "05:00", 3000)])
    idx = await an.index(24)
    assert [p["n"] for p in idx["series"]] == [2, 2, 2]          # B's price is carried forward, basket stays constant
    assert [p["value"] for p in idx["series"]] == [100.0, 100.0, 100.0]


async def test_scheduler_runs_only_due_jobs(pool):
    p = FakePrimary(rows())
    s, repo, bus, orch, an = build(pool, p)
    await repo.upsert_route("DEL", "BOM", [7], 60)
    sch = Scheduler(repo, orch, an, s)
    assert await sch.run_cycle() == 1 and p.calls == 1
    assert await sch.run_cycle() == 0                  # fresh now
    assert await pool.fetchval("SELECT count(*) FROM index_points") == 1
    # a recent FAILED attempt is not retried before RETRY_MINUTES
    await repo.upsert_route("DEL", "HYD", [7], 60)
    orch.primary = FakePrimary([])
    assert await sch.run_cycle() == 1 and await sch.run_cycle() == 0
