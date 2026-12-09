"""
Deterministic conversation understanding. No I/O, no LLM.

Why this exists: a small local model is unreliable at remembering the route and date,
parsing "next Friday", resolving "Hyderabad", or doing arithmetic. Professional assistants
do these in code. This module gives the backend one trustworthy answer to:
  - which cities did the user mean? (resolve_city / mention_spans)
  - which date did the user mean? (parse_date)
  - what route/date is this conversation about? (conversation_state)
  - what does the user want to do? (detect_intent)
  - how much can they save? (savings_summary)
The language model is only used to explain results, never to decide these.
"""
import re
from datetime import date, timedelta

# ---------------------------------------------------------------------------
# Cities
# ---------------------------------------------------------------------------

# Safety net for common Indian cities. The project's own airport dataset (airports.py) is
# always tried first; this only fills gaps, so a missing city never blocks a user.
CITY_ALIASES = {
    "delhi": "DEL", "new delhi": "DEL", "mumbai": "BOM", "bombay": "BOM",
    "bangalore": "BLR", "bengaluru": "BLR", "hyderabad": "HYD",
    "chennai": "MAA", "madras": "MAA", "kolkata": "CCU", "calcutta": "CCU",
    "pune": "PNQ", "ahmedabad": "AMD", "jaipur": "JAI", "lucknow": "LKO",
    "goa": "GOI", "kochi": "COK", "cochin": "COK",
    "thiruvananthapuram": "TRV", "trivandrum": "TRV", "chandigarh": "IXC",
    "patna": "PAT", "bhubaneswar": "BBI", "indore": "IDR", "nagpur": "NAG",
    "guwahati": "GAU", "srinagar": "SXR", "varanasi": "VNS", "coimbatore": "CJB",
    "visakhapatnam": "VTZ", "vizag": "VTZ", "amritsar": "ATQ", "ranchi": "IXR",
    "raipur": "RPR", "bhopal": "BHO", "udaipur": "UDR", "mangalore": "IXE",
    "mangaluru": "IXE", "surat": "STV", "vadodara": "BDQ", "dehradun": "DED",
    "leh": "IXL", "port blair": "IXZ", "jammu": "IXJ", "madurai": "IXM",
    "tiruchirappalli": "TRZ", "trichy": "TRZ", "jodhpur": "JDH",
    "kozhikode": "CCJ", "calicut": "CCJ", "agartala": "IXA", "imphal": "IMF",
    "bagdogra": "IXB", "siliguri": "IXB", "belgaum": "IXG", "belagavi": "IXG",
    "bangalore": "BLR","blr": "BLR","bangalore city": "BLR",
}
KNOWN_CODES = frozenset(CITY_ALIASES.values())


def make_resolver(base=None):
    """
    Build resolve(name) -> IATA code or None.
    Order: the project's own resolver, then an upper-case code like "HYD", then the alias table.
    """
    def resolve(name):
        if not name:
            return None

        text = str(name).strip()

        if base:
            try:
                code = base(text)
            except Exception:
                code = None
            if code:
                return code

        if re.fullmatch(r"[A-Z]{3}", text) and text in KNOWN_CODES:
            return text

        key = re.sub(r"\b(?:international\s+)?airport\b", "", text.lower())
        return CITY_ALIASES.get(" ".join(key.split()))

    return resolve


def mention_spans(text: str, resolve) -> list:
    """Places named in the message, in order, as (words as typed, code)."""
    if not text:
        return []

    words = re.findall(r"[A-Za-z]+(?:['’][A-Za-z]+)?", text)
    found = []
    i = 0

    while i < len(words):
        match = None
        length_used = 0

        for length in range(min(4, len(words) - i), 0, -1):
            phrase = " ".join(words[i:i + length])
            code = resolve(phrase)
            if code:
                match = (phrase, code)
                length_used = length
                break

        if match:
            found.append(match)
            i += length_used
        else:
            i += 1

    return found


def route_from_message(text: str, spans: list):
    """(origin, destination) when the message names two places; handles 'to Pune from Delhi'."""
    if len(spans) < 2:
        return None

    (a, a_code), (b, b_code) = spans[0], spans[1]
    low = text.lower()
    ia = low.find(a.lower())
    ib = low.find(b.lower(), ia + len(a)) if ia >= 0 else -1

    if ia >= 0 and ib >= 0:
        between = low[ia + len(a):ib]
        before_a = low[max(0, ia - 8):ia]
        if re.search(r"\bto\s*$", before_a) and re.search(r"\bfrom\b", between):
            return b_code, a_code

    return a_code, b_code



def single_place_role(text: str, span) -> str:
    """
    Identify whether a single mentioned city updates the origin or destination.
    Supports normal route phrases and explicit route corrections.
    """
    phrase = span[0]
    low = text.lower()
    i = low.find(phrase.lower())

    if i < 0:
        return ""

    before = low[max(0, i - 60):i]
    
    # Explicit origin corrections
    if re.search(
        r"\b(?:origin|departure|departing|departure city|from city)"
        r"\b(?:\s+(?:to|as))?\s*$",
        before
    ):
        return "origin"

    # Explicit destination corrections
    if re.search(
        r"\b(?:destination|arrival|arriving|arrival city|destination city)"
        r"\b(?:\s+(?:to|as))?\s*$",
        before
    ):
        return "dest"

    # Ordinary route wording
    if re.search(r"\bfrom\s*$", before):
        return "origin"

    if re.search(r"\b(?:to|into|for)\s*$", before):
        return "dest"

    return ""


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------

_MON = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_MONTH_NUM = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
              "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _safe(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _with_year(day: int, month: int, year, today: date):
    if year:
        y = int(year)
        return _safe(y + 2000 if y < 100 else y, month, day)

    candidate = _safe(today.year, month, day)
    if candidate is None:
        return None

    # "2 Jan" said in December means next year; "5 Dec" said on 7 Dec is simply in the past.
    if candidate < today - timedelta(days=30):
        return _safe(today.year + 1, month, day)
    return candidate



def parse_date(text: str, today: date, base_date: date = None):
    """Parse explicit dates and relative-date follow-ups."""
    t = (text or "").lower()
    base = base_date or today

    # Explicit ISO date
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        return _safe(int(m[1]), int(m[2]), int(m[3]))

    # Day Month
    m = re.search(
        r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON +
        r"\b(?:,?\s+(\d{4}))?", t
    )
    if m:
        return _with_year(int(m[1]), _MONTH_NUM[m[2][:3]], m[3], today)

    # Month Day
    m = re.search(
        _MON + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?",
        t
    )
    if m:
        return _with_year(int(m[2]), _MONTH_NUM[m[1][:3]], m[3], today)

    # Numeric date (Indian DD/MM/YYYY format)
    m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", t) or \
        re.search(r"\b(\d{1,2})-(\d{1,2})-(\d{2,4})\b", t)
    if m:
        return _with_year(int(m[1]), int(m[2]), m[3], today)

    # Relative to the previously discussed travel date
    if re.search(
        r"\b(?:next|following)\s+day\b|\bday\s+after\s+that\b|"
        r"\b(?:one|1)\s+day\s+later\b", t
    ):
        return base + timedelta(days=1)

    relative_days = {
        "two": 2, "three": 3, "four": 4,
        "five": 5, "six": 6, "seven": 7,
    }

    m = re.search(
        r"\b(two|three|four|five|six|seven|[2-7])\s+days?\s+later\b",
        t
    )
    if m:
        days = relative_days.get(m[1], int(m[1]) if m[1].isdigit() else 0)
        return base + timedelta(days=days)

    # Relative to today's actual date
    m = re.search(
        r"\bin\s+(one|two|three|four|five|six|seven|[1-7])\s+days?\b",
        t
    )
    if m:
        days = relative_days.get(m[1], int(m[1]) if m[1].isdigit() else 1)
        return today + timedelta(days=days)

    if re.search(r"\bday\s+after\s+tomorrow\b", t):
        return today + timedelta(days=2)

    if re.search(r"\btomorrow\b", t):
        return today + timedelta(days=1)

    if re.search(r"\b(?:today|tonight)\b", t):
        return today

    # Weekdays
    m = re.search(
        r"\b(?:next\s+|this\s+|coming\s+|on\s+)?(" +
        "|".join(_WEEKDAYS) + r")\b", t
    )
    if m:
        ahead = (_WEEKDAYS.index(m[1]) - today.weekday()) % 7
        return today + timedelta(days=ahead or 7)

    return None



# ---------------------------------------------------------------------------
# Conversation state
# ---------------------------------------------------------------------------

_TABLE_ROUTE_RE = re.compile(r"\b([A-Z]{3})\s*(?:->|→)\s*([A-Z]{3})\s+on\s+(\d{4}-\d{2}-\d{2})")


def conversation_state(history: list, resolve, today: date) -> dict:
    """
    Recover the route and date the conversation is about, from the messages themselves.
    Works with a stateless client: fare tables the bot printed carry "DEL->BOM on 2026-12-20".
    Later messages override earlier ones; a new date keeps the route and vice versa.
    """
    state = {"origin": None, "dest": None, "date": None}

    for m in history:
        text = m.get("content", "")

        
        if m.get("role") == "assistant":
            hit = _TABLE_ROUTE_RE.search(text)
            if hit:
                # Never trust airport codes printed in assistant messages.
                assistant_origin = resolve(hit[1])
                assistant_dest = resolve(hit[2])

                if assistant_origin and assistant_dest:
                    state["origin"] = assistant_origin
                    state["dest"] = assistant_dest

                    d = parse_date(hit[3], today)
                    if d:
                        state["date"] = d
            continue


        spans = mention_spans(text, resolve)
        route = route_from_message(text, spans)

        if route:
            state["origin"], state["dest"] = route
        elif len(spans) == 1:
            role = single_place_role(text, spans[0])
            code = spans[0][1]
            if role == "origin":
                state["origin"] = code
            elif role == "dest":
                state["dest"] = code
            elif state["origin"] is None:
                state["origin"] = code
            elif state["dest"] is None:
                state["dest"] = code

        d = parse_date(text, today, base_date=state["date"] or today)
        if d:
            state["date"] = d

    return state


def state_has_route(state: dict) -> bool:
    return bool(state.get("origin") and state.get("dest"))


def state_complete(state: dict) -> bool:
    return state_has_route(state) and state.get("date") is not None


# ---------------------------------------------------------------------------
# Intent
# ---------------------------------------------------------------------------

_REFRESH_RE = re.compile(
    r"\b(fresh|live|refresh|update|updated|real[\s-]?time|right\s+now)\b", re.I)
_TREND_RE = re.compile(
    r"\b(trend(?:s|ing)?|volatil\w*|analy[sz]\w*|"
    r"24[\s-]?h(?:ou)?rs?|movement|moved|history|historical)\b", re.I)
_SAVINGS_RE = re.compile(
    r"\b(sav(?:e|es|ing|ings)|difference|how\s+much\s+(?:cheaper|more|less)|compar\w*|"
    r"spread|gap|cheaper|worth\s+switching)\b", re.I)
_FARES_RE = re.compile(
    r"\b(cheap(?:est)?|lowest|fares?|prices?|cost|flights?|tickets?|options|deals?)\b")

_PREDICT_RE = re.compile(
    r"\b(predict\w*|forecast\w*|future\s+(?:prices?|fares?)|"
    r"will\s+(?:the\s+)?(?:prices?|fares?|flights?|airfares?)\s+(?:go|drop|rise|increase|decrease|fall|come|get)|"
    r"(?:prices?|fares?)\s+(?:going|likely|expected)\s+to|"
    r"expected\s+to\s+(?:drop|rise|fall|increase|decrease))\b", re.I)

_CONFIRM_RE = re.compile(
    r"^\W*(?:yes|yeah|yep|yup|sure|ok(?:ay)?|please(?:\s+do)?|go\s+ahead|do\s+it|confirm)\W*"
    r"(?:please\W*)?$", re.I)

IMPERATIVE_RE = re.compile(
    r"^\W*(?:yes|yeah|sure|ok(?:ay)?|please|now|just|get|show|find|give|check|see|list|display|"
    r"refresh|update|fetch|compare|and|also|what\s+about|how\s+about)\b", re.I)



def detect_intents(text: str) -> list:
    """Detect all applicable intents in one message."""
    if not text:
        return []

    intents = []

    if _REFRESH_RE.search(text):
        intents.append("refresh")

    if _TREND_RE.search(text):
        intents.append("trend")

    if _SAVINGS_RE.search(text):
        intents.append("savings")

    if _FARES_RE.search(text):
        intents.append("fares")

    return intents


def detect_intent(text: str):
    """Backward-compatible single-intent detection."""
    intents = detect_intents(text)
    return intents[0] if intents else None

def is_prediction(text: str) -> bool:
    return bool(_PREDICT_RE.search(text))


def is_bare_confirmation(text: str) -> bool:
    return bool(_CONFIRM_RE.match(text))


def pending_refresh_offer(history: list) -> bool:
    """Did the bot's last message offer to fetch fresh prices?"""
    for m in reversed(history):
        if m.get("role") == "assistant":
            text = m.get("content", "")
            return bool(
                re.search(r"\bfresh\s+(?:prices|fares)\b", text, re.I)
                and re.search(r"ask\s+me|would\s+you\s+like|want\s+me|shall\s+i|i\s+can|can\s+fetch", text, re.I)
            )
    return False


# ---------------------------------------------------------------------------
# Deterministic fare maths
# ---------------------------------------------------------------------------

def savings_summary(cheapest_per_source: list):
    """
    Lowest vs highest provider (each provider's own cheapest fare) and the difference.
    Computed here, never by the language model. None when fewer than two providers.
    """
    rows = [r for r in cheapest_per_source if isinstance(r.get("fare_inr"), (int, float))]
    if len(rows) < 2:
        return None

    low = min(rows, key=lambda r: r["fare_inr"])
    high = max(rows, key=lambda r: r["fare_inr"])

    return {
        "cheapest": {"source": low["source"], "fare_inr": low["fare_inr"]},
        "highest": {"source": high["source"], "fare_inr": high["fare_inr"]},
        "amount": high["fare_inr"] - low["fare_inr"],
        "providers": len(rows),
    }