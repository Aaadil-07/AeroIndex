"""
Fare validator: the gate between scraped/API rows and the database.

Scraped data is noisy (the card parser can pick up EMI amounts, ads, other routes...). Every row must pass
structural checks, sanity bounds and an outlier test against recent history before it is stored. Rejected
rows are kept (with a reason) in `rejected_observations` so parser regressions are visible.
"""
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

KNOWN_SOURCES = {"Air India Direct", "Air India Express", "IndiGo", "MakeMyTrip", "Skyscanner"}
MIN_FARE_INR = 800
MAX_FARE_INR = 200_000
MIN_DURATION_MIN = 30
MAX_DURATION_MIN = 16 * 60
OUTLIER_LOW_RATIO = 0.35   # < 35% of the recent median
OUTLIER_HIGH_RATIO = 4.0   # > 4x the recent median
MIN_BASELINE_SAMPLES = 10  # need this much history before the outlier test applies
SUSPICIOUS_REJECT_SHARE = 0.5

FLIGHT_RE = re.compile(r"^[A-Z0-9]{2}\d{2,4}$")
# placeholder codes the scraper emits when a card has no flight number
PLACEHOLDER_FLIGHTS = {"AI", "IX", "6E", "FLIGHT"}

KNOWN_AIRLINE_NAMES = {
    "INDIGO",
    "AIRINDIA",
    "AIRINDIAEXPRESS",
    "AKASAAIR",
    "SPICEJET",
    "ALLIANCEAIR",
    "STARAIR",
    "FLY91",
}


def _is_known_airline_label(value: str) -> bool:
    # Also supports multiple airlines, e.g. "IndiGo + Air India".
    parts = re.split(r"\s*\+\s*", value.strip())
    return bool(parts) and all(
        re.sub(r"[^A-Z0-9]", "", part.upper()) in KNOWN_AIRLINE_NAMES
        for part in parts
    )
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


@dataclass
class Baseline:
    median: float
    samples: int


@dataclass
class ValidationResult:
    accepted: list = field(default_factory=list)
    rejected: list = field(default_factory=list)  # [{"reason": str, "row": dict}]

    @property
    def suspicious(self) -> bool:
        total = len(self.accepted) + len(self.rejected)
        return total >= 4 and len(self.rejected) / total > SUSPICIOUS_REJECT_SHARE

    def reasons(self) -> dict:
        out = {}
        for r in self.rejected:
            out[r["reason"]] = out.get(r["reason"], 0) + 1
        return out


def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def _check(row: dict, origin: str, dest: str, iso_date: str, baseline: Optional[Baseline],
           allowed_sources: Optional[set] = KNOWN_SOURCES):
    """Return (normalized_row, None) or (None, reason)."""
    if not isinstance(row, dict):
        return None, "not an object"
    for key in ("Source", "Flight", "Departure", "Arrival", "Fare_INR"):
        if row.get(key) in (None, ""):
            return None, f"missing {key}"

    source = str(row["Source"])
    if allowed_sources is not None and source not in allowed_sources:
        return None, f"unknown source {source!r}"
    if len(source) > 60:
        return None, "source name too long"

    if row.get("Route") and row["Route"] != f"{origin}->{dest}":
        return None, f"route mismatch ({row['Route']})"
    if row.get("Date") and row["Date"] != iso_date:
        return None, f"date mismatch ({row['Date']})"

    dep, arr = str(row["Departure"]), str(row["Arrival"])
    if not TIME_RE.match(dep) or not TIME_RE.match(arr):
        return None, "bad time format"
    if dep == arr:
        return None, "departure equals arrival"
    duration = (_minutes(arr) - _minutes(dep)) % (24 * 60)
    if not MIN_DURATION_MIN <= duration <= MAX_DURATION_MIN:
        return None, f"implausible duration ({duration} min)"

    try:
        fare = int(row["Fare_INR"])
    except (TypeError, ValueError):
        return None, "fare not a number"
    if not MIN_FARE_INR <= fare <= MAX_FARE_INR:
        return None, f"fare out of bounds ({fare})"

    flight = str(row["Flight"]).replace(" ", "").replace("-", "").upper()
    if (
    flight not in PLACEHOLDER_FLIGHTS
    and not FLIGHT_RE.fullmatch(flight)
    and not _is_known_airline_label(flight)
):
        return None, f"bad flight number ({flight})"

    if baseline and baseline.samples >= MIN_BASELINE_SAMPLES and baseline.median > 0:
        ratio = fare / baseline.median
        if ratio < OUTLIER_LOW_RATIO or ratio > OUTLIER_HIGH_RATIO:
            return None, f"outlier vs recent median ({fare} vs {baseline.median:.0f})"

    return {
        "source": source,
        "flight_no": flight,
        "departure": dep,
        "arrival": arr,
        "fare_inr": fare,
        "raw_summary": str(row.get("Raw_Summary") or "")[:180],
    }, None


def validate_rows(rows, origin: str, dest: str, iso_date: str,
                  baseline: Optional[Baseline] = None,
                  allowed_sources: Optional[set] = KNOWN_SOURCES) -> ValidationResult:
    """
    Validate and de-duplicate a batch of scraper-format rows.
    `allowed_sources=None` accepts any source name (used for third-party API providers).
    """
    try:
        datetime.strptime(iso_date, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"bad date {iso_date!r}")

    result = ValidationResult()
    seen = set()
    for row in rows or []:
        norm, reason = _check(row, origin, dest, iso_date, baseline, allowed_sources)
        if reason:
            result.rejected.append({"reason": reason, "row": row if isinstance(row, dict) else {"value": str(row)}})
            continue
        key = (norm["source"], norm["flight_no"], norm["departure"], norm["arrival"], norm["fare_inr"])
        if key in seen:
            result.rejected.append({"reason": "duplicate", "row": row})
            continue
        seen.add(key)
        result.accepted.append(norm)
    return result
