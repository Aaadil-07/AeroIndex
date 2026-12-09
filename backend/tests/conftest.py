import os
from datetime import datetime, timedelta, timezone

import pytest_asyncio

from app.config import IST, Settings
from app.db import create_pool

TEST_DSN = os.getenv("TEST_DATABASE_URL", "postgresql://postgres@localhost:55432/airfare_test")


def make_settings(**kw) -> Settings:
    base = dict(database_url=TEST_DSN, admin_token="secret", scheduler_enabled=False,
                fallback_provider="none", min_valid_rows=3, refresh_cooldown_seconds=120)
    base.update(kw)
    return Settings(**base)


def good_row(source="IndiGo", flight="6E2145", dep="06:00", arr="08:10", fare=4000, origin="DEL", dest="BOM", d="2026-12-10"):
    return {"Source": source, "Flight": flight, "Route": f"{origin}->{dest}", "Date": d,
            "Departure": dep, "Arrival": arr, "Fare_INR": fare, "Raw_Summary": "x"}


@pytest_asyncio.fixture
async def pool():
    p = await create_pool(TEST_DSN)
    async with p.acquire() as c:
        await c.execute("TRUNCATE tracked_routes, scrape_runs, fare_observations, rejected_observations, index_points RESTART IDENTITY CASCADE")
    yield p
    await p.close()
