
"""Airport lookup backed by the PostgreSQL airports table."""

import re

# Explicit aliases for common alternative city codes and names.
CODE_ALIASES = {
    "MUM": "BOM",
}

CITY_ALIASES = {
    "delhi": "new delhi",
    "bombay": "mumbai",
    "bangalore": "bengaluru",
    "madras": "chennai",
    "calcutta": "kolkata",
    "cochin": "kochi",
    "trivandrum": "thiruvananthapuram",
    "vizag": "visakhapatnam",
    "goa": "vasco da gama",
}

IATA_RE = re.compile(r"^[A-Z]{3}$")

# Loaded once during FastAPI startup.
_BY_IATA = {}
_BY_ICAO = {}
_BY_CITY = {}
_BY_NAME = {}


async def load_airports(pool):
    """Load airport records from PostgreSQL into memory."""
    rows = await pool.fetch("""
        SELECT iata, icao, name, city, scheduled_service
        FROM airports
        WHERE country_code = 'IN'
    """)

    by_iata = {}
    by_icao = {}
    by_city = {}
    by_name = {}

    for row in rows:
        iata = row["iata"].strip().upper()
        name = row["name"].strip().lower()
        city = (row["city"] or "").strip().lower()
        icao = (row["icao"] or "").strip().upper()

        airport = {
            "iata": iata,
            "name": row["name"],
            "city": row["city"],
            "scheduled_service": row["scheduled_service"],
        }

        by_iata[iata] = airport

        if icao:
            by_icao[icao] = iata

        if city:
            by_city.setdefault(city, []).append(iata)

        if name:
            by_name[name] = iata

    global _BY_IATA, _BY_ICAO, _BY_CITY, _BY_NAME

    _BY_IATA = by_iata
    _BY_ICAO = by_icao
    _BY_CITY = by_city
    _BY_NAME = by_name

    return len(_BY_IATA)



def resolve_airport(text) -> str | None:
    """
    Resolve an Indian city, airport name, IATA code or ICAO code.

    Returns the canonical IATA code, or None if unknown/ambiguous.
    """
    value = str(text or "").strip()

    if not value:
        return None

    normalized = re.sub(r"\s+", " ", value).lower()

    # Resolve city aliases.
    normalized = CITY_ALIASES.get(normalized, normalized)

    # Resolve airport names.
    if normalized in _BY_NAME:
        return _BY_NAME[normalized]

    # Resolve city names.
    city_matches = _BY_CITY.get(normalized, [])

    if city_matches:
        scheduled_matches = [
            iata
            for iata in city_matches
            if _BY_IATA[iata]["scheduled_service"]
        ]

        if len(scheduled_matches) == 1:
            return scheduled_matches[0]

        if len(scheduled_matches) > 1:
            return None

        if len(city_matches) == 1:
            return city_matches[0]

        return None

    # Resolve IATA / ICAO codes.
    code = value.upper()

    if code in CODE_ALIASES:
        code = CODE_ALIASES[code]

    if code in _BY_IATA:
        return code

    if code in _BY_ICAO:
        return _BY_ICAO[code]

    if not IATA_RE.fullmatch(code):
        return None

    return None
