"""
SYNTHETIC fares for development and UI testing only. Rows are stored with provider='demo' and are hidden
from every endpoint unless DEMO_MODE=true. Never enable DEMO_MODE in production.
"""
import hashlib
import math
import random
from datetime import datetime, timedelta, timezone

from .api_fallback import ApiFareProvider

CARRIERS = [("IndiGo", "6E"), ("Air India Direct", "AI"), ("Air India Express", "IX"),
            ("MakeMyTrip", "6E"), ("Skyscanner", "AI")]


def base_fare(origin: str, dest: str) -> int:
    h = int(hashlib.sha256(f"{min(origin, dest)}{max(origin, dest)}".encode()).hexdigest(), 16)
    return 2800 + h % 4200


class DemoProvider(ApiFareProvider):
    name = "demo"
    allowed_sources = None

    def __init__(self, now=None):
        self._now = now  # injectable clock for deterministic seeding

    async def search(self, origin, dest, date_iso):
        now = self._now or datetime.now(timezone.utc)
        days_out = max(1, (datetime.strptime(date_iso, "%Y-%m-%d").date() - now.date()).days)
        urgency = 1.0 + 0.9 * math.exp(-days_out / 6.0)          # fares climb as departure nears
        wave = 1.0 + 0.06 * math.sin(now.hour / 24 * 2 * math.pi)  # mild intraday movement
        rng = random.Random(f"{origin}{dest}{date_iso}{now:%Y%m%d%H}")
        rows = []
        for i, (source, code) in enumerate(CARRIERS):
            for j in range(3):
                dep_min = (5 * 60 + (i * 3 + j) * 97) % (24 * 60)
                dur = 90 + (base_fare(origin, dest) % 60)  # deterministic (str hash() is randomized per process)
                arr_min = (dep_min + dur) % (24 * 60)
                fare = int(base_fare(origin, dest) * urgency * wave * rng.uniform(0.9, 1.25))
                rows.append({
                    "Source": source, "Flight": f"{code}{100 + i * 37 + j * 11}", "Route": f"{origin}->{dest}",
                    "Date": date_iso, "Departure": f"{dep_min // 60:02d}:{dep_min % 60:02d}",
                    "Arrival": f"{arr_min // 60:02d}:{arr_min % 60:02d}", "Fare_INR": fare,
                    "Raw_Summary": "demo",
                })
        return rows
