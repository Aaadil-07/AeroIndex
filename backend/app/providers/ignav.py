
"""Ignav flight-search API adapter.

Used as the secondary provider when scraper results are thin or suspicious.
Only verified INR itineraries with usable flight and timing data are returned.
"""
import os
import logging
from datetime import datetime

import httpx

from .api_fallback import ApiFareProvider

log = logging.getLogger("ignav")

IGNAV_URL = "https://ignav.com/api/fares/one-way"


class IgnavProvider(ApiFareProvider):
    name = "ignav"
    allowed_sources = None

    def __init__(self):
        self.api_key = os.getenv("IGNAV_API_KEY", "").strip()
        self.market = os.getenv("IGNAV_MARKET", "IN").strip().upper()
        self.cabin_class = os.getenv("IGNAV_CABIN_CLASS", "economy").strip()

    async def search(self, origin: str, dest: str, date_iso: str) -> list:
        if not self.api_key:
            raise RuntimeError("IGNAV_API_KEY is missing from backend/.env")

        payload = {
            "origin": origin,
            "destination": dest,
            "departure_date": date_iso,
            "market": self.market,
            "cabin_class": self.cabin_class,
            "adults": 1,
            # "allow_self_transfer": False,
        }

        headers = {
            "X-Api-Key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        async with httpx.AsyncClient(timeout=45.0) as client:
            response = await client.post(
                IGNAV_URL,
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()

        if not isinstance(data, dict):
            raise ValueError("Ignav returned an unexpected response")

        itineraries = data.get("itineraries", [])
        if not isinstance(itineraries, list):
            raise ValueError("Ignav response has no valid itineraries list")

        rows = []

        for item in itineraries:
            try:
                price = item.get("price") or {}

                # Never mix foreign-currency or unverified prices into the INR index.
                if str(price.get("currency", "")).upper() != "INR":
                    continue

                if str(price.get("status", "")).lower() != "verified":
                    continue

                amount = price.get("amount")
                fare = int(round(float(amount)))

                outbound = item.get("outbound") or {}
                segments = outbound.get("segments") or []

                if not segments:
                    continue

                first = segments[0]
                last = segments[-1]

                dep_dt = datetime.fromisoformat(
                    first["departure_time_local"]
                )
                arr_dt = datetime.fromisoformat(
                    last["arrival_time_local"]
                )

                flight_code = str(
                    first.get("marketing_carrier_code") or ""
                ).strip().upper()

                flight_number = str(
                    first.get("flight_number") or ""
                ).strip().upper()

                # Combine the marketing carrier code and flight number.
                flight = (
                    flight_code + flight_number
                    if flight_code and flight_number
                    else flight_number
                )

                if not flight:
                    continue

                segment_summary = []
                for segment in segments:
                    code = segment.get("marketing_carrier_code") or ""
                    number = segment.get("flight_number") or ""
                    segment_summary.append(f"{code}{number}".strip())

                duration = outbound.get("duration_minutes")
                summary = (
                    f"Ignav verified; "
                    f"segments={len(segments)}; "
                    f"flights={','.join(segment_summary)}; "
                    f"duration_min={duration}; "
                    f"ignav_id={item.get('ignav_id', '')}"
                )

                rows.append({
                    "Source": "Ignav",
                    "Flight": flight,
                    "Route": f"{origin}->{dest}",
                    "Date": date_iso,
                    "Departure": dep_dt.strftime("%H:%M"),
                    "Arrival": arr_dt.strftime("%H:%M"),
                    "Fare_INR": fare,
                    "Raw_Summary": summary[:180],
                })

            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                log.debug("Skipping malformed Ignav itinerary: %s", exc)
                continue

        log.info(
            "Ignav returned %d usable verified INR itineraries for %s->%s %s",
            len(rows), origin, dest, date_iso,
        )

        return rows
