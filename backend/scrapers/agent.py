import argparse
import asyncio
import json
import logging
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote
import zendriver as zd
import zendriver.cdp.input_ as cdp_input

SCRIPT_DIR = Path(__file__).resolve().parent
PROFILE_DIR = SCRIPT_DIR / "zd_profile"
LOG_FILE = SCRIPT_DIR / "agent.log"
OUT_JSON = SCRIPT_DIR / "fares_output.json"
MMT_DIAG_JSON = SCRIPT_DIR / "mmt_diag.json"
MMT_SNAPSHOT_HTML = SCRIPT_DIR / "mmt_snapshot.html"

logger = logging.getLogger("FlightFareAgent")
logger.setLevel(logging.DEBUG)
logger.handlers.clear()

_formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
_file_handler = logging.FileHandler(LOG_FILE, mode="w", encoding="utf-8")
_file_handler.setFormatter(_formatter)
_stream_handler = logging.StreamHandler()
_stream_handler.setFormatter(_formatter)

logger.addHandler(_file_handler)
logger.addHandler(_stream_handler)

TIME_24_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
TIME_12_RE = re.compile(r"\b(1[0-2]|0?[1-9]):([0-5]\d)\s*(AM|PM)\b", re.IGNORECASE)
FLIGHT_NO_RE = re.compile(r"\b(?:6E|AI|IX|QP|SG|UK|9I)\s?-?\s?\d{2,4}\b", re.IGNORECASE)
FARE_CURRENCY_RE = re.compile(r"(?:₹|INR\s?)\s?([1-9]\d{0,2}(?:,\d{2,3})+|[1-9]\d{3,})", re.IGNORECASE)
FARE_PLAIN_RE = re.compile(r"\b([1-9]\d{0,2}(?:,\d{2,3})+)\b")
# Sanity bounds only (not a "typical fare" filter): real domestic one-way fares can be well under 2,500.
MIN_TICKET_FARE_INR = 800
MAX_TICKET_FARE_INR = 200000
# Amounts preceded by these words are not the ticket price (discounts, EMI, fees, taxes...).
NON_FARE_CONTEXT_RE = re.compile(
    r"\b(?:save|saving|savings|off|discount|cashback|emi|fee|fees|tax|taxes|convenience|refund|reward|coupon|get)\b"
    r"(?:\s*(?:from|starting|at|of|up\s*to|just|only|extra|flat|:|-))*\s*$",
    re.IGNORECASE,
)
# Pre-compiled once instead of on every card (identical patterns to the inline ones they replace).
RAW_TIME_RE = re.compile(r"\b(?:(?:1[0-2]|0?[1-9]):[0-5]\d\s*(?:AM|PM)|(?:[01]?\d|2[0-3]):[0-5]\d)\b", re.IGNORECASE)
FARE_TAIL_RE = re.compile(r"\s*(?:off|cashback|discount|/\s*month|per\s*month)\b", re.IGNORECASE)

# ---------------------------------------------------------------------------
# Speed settings. Results pages used to be waited for with fixed sleeps (14-18 s). They are now polled and the wait
# ends once results exist and have stopped changing; the old sleep length is kept as the upper bound, so the worst
# case is the same as before. `--fixed-waits` on the command line turns all of this off (old timings, old scrolling).
# ---------------------------------------------------------------------------
ADAPTIVE_WAITS = True
POLL_INTERVAL_S = 0.75   # how often a results page is probed while waiting
SCROLL_SETTLE_S = 0.5    # pause after each scroll step (was 0.75 with smooth scrolling)
AIR_INDIA_EXPRESS_TIMEOUT_S = 37.0


def _pick_ticket_fare(text: str):
    """
    Choose the most plausible ticket price from a flight card's text.
    - flight numbers are stripped first so e.g. 'AI 1234' is never read as a fare
    - only amounts with a currency marker (₹ / INR) are considered unless none exist,
      in which case comma-formatted numbers are used as a weaker fallback
    - amounts preceded by words like 'save', 'EMI', 'fee' are skipped
    - the lowest remaining plausible value is returned (cards may show strike-through + final price)
    """
    cleaned = FLIGHT_NO_RE.sub(" ", text)

    def _collect(regex):
        vals = []
        for m in regex.finditer(cleaned):
            before = cleaned[max(0, m.start() - 24):m.start()]
            after = cleaned[m.end():m.end() + 14]
            if NON_FARE_CONTEXT_RE.search(before) or FARE_TAIL_RE.match(after):
                continue
            try:
                v = int(m.group(1).replace(",", ""))
            except (ValueError, IndexError):
                continue
            if MIN_TICKET_FARE_INR <= v <= MAX_TICKET_FARE_INR:
                vals.append(v)
        return vals

    vals = _collect(FARE_CURRENCY_RE)
    if not vals:
        vals = _collect(FARE_PLAIN_RE)
    return min(vals) if vals else None

SHADOW_WALKER_JS = """
function queryAllDeep(root = document, out = []) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    let node = walker.currentNode;
    while (node) {
        if (node instanceof Element) {
            out.push(node);
            if (node.shadowRoot) {
                queryAllDeep(node.shadowRoot, out);
            }
        }
        node = walker.nextNode();
    }
    return out;
}
function isInsideChromeLandmark(el) {
    return Boolean(el.closest && el.closest('header, nav, footer'));
}
function getCenterCoords(el) {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return null;
    return {
        x: Math.round(r.left + r.width / 2),
        y: Math.round(r.top + r.height / 2)
    };
}
"""


# ---------------------------------------------------------------------------
# Date-picker helpers shared by the Air India and IndiGo calendar logic.
# Built from the captured DOM (captured_date_dom.json):
#   * Air India : tailwind modal, two month panes, each pane = <div> holding a
#                 title + <div class="grid grid-cols-7"> of <button class="aspect-square ...">.
#                 Month arrows are <button class="p-1.5 ..."><svg>chevron</svg></button>
#                 (prev path "M15 19l-7-7 7-7"), selection needs the red "Confirm" button.
#   * IndiGo    : react-date-range. Day = button.rdrDay > span.rdrDayNumber >
#                 div.custom-calendar-day[data-date=YYYY-MM-DD] > span.date[aria-label="Thursday, 11 March 2027"].
#                 Arrows are button.rdrNextButton / button.rdrPprevButton
#                 (aria-label "Next Month" / "Previous Month") whose box is 0x0 px.
# ---------------------------------------------------------------------------
DATEPICK_COMMON_JS = r"""
const MON_NAMES = ['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'];
const MON_RE = /\b(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\b\.?,?\s*(?:of\s+)?(\d{4})\b/i;
function parseMonthYear(text) {
    const m = MON_RE.exec(String(text || ''));
    if (!m) return null;
    const idx = MON_NAMES.indexOf(m[1].slice(0, 3).toLowerCase());
    if (idx < 0) return null;
    return {year: parseInt(m[2], 10), month: idx + 1, label: m[1] + ' ' + m[2]};
}
function visEl(el) {
    const r = el.getBoundingClientRect();
    const s = window.getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
}
"""

# Air India: one entry per visible month pane (pane = parent of the 7-column day grid).
AI_PANES_JS = r"""
function aiPanes() {
    const out = [];
    const grids = queryAllDeep(document).filter(el => {
        if (el.tagName !== 'DIV' || isInsideChromeLandmark(el)) return false;
        if (!/(^|\s)grid-cols-7(\s|$)/.test(String(el.className || ''))) return false;
        return visEl(el) && !!el.querySelector('button.aspect-square');
    });
    for (const grid of grids) {
        const pane = grid.parentElement;
        if (!pane) continue;
        let head = '';
        for (const c of Array.from(pane.children)) {
            if (c === grid) break;
            head += ' ' + String(c.innerText || c.textContent || '');
        }
        const ym = parseMonthYear(head) || parseMonthYear(pane.innerText);
        if (!ym) continue;
        const r = grid.getBoundingClientRect();
        out.push({grid: grid, year: ym.year, month: ym.month, label: ym.label,
                  left: r.left, right: r.right, top: r.top, bottom: r.bottom});
    }
    out.sort((a, b) => (a.left - b.left) || (a.top - b.top));
    return out;
}
"""

_MONTH_ABBR = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


AI_FIELD_JS = r"""
function aiWidget() {
    const w = queryAllDeep(document).filter(el =>
        el.classList && el.classList.contains('ai-booking-widget') && visEl(el));
    return w.length ? w[0] : document.body;
}
function aiFieldBtn(name) {
    const want = String(name || '').trim().toLowerCase();
    const roots = [aiWidget(), document.body];
    for (const root of roots) {
        if (!root) continue;
        const btns = Array.from(queryAllDeep(root)).filter(el => {
            if (el.tagName !== 'BUTTON' || isInsideChromeLandmark(el) || !visEl(el)) return false;
            const r = el.getBoundingClientRect();
            if (r.width < 25 || r.height < 18) return false;
            const norm = String(el.innerText || '').trim().replace(/\s+/g, ' ');
            if (!norm || /search\s+city\s+or\s+airport/i.test(norm)) return false;
            const firstLine = (String(el.innerText || '').trim().split('\n')[0] || '').trim().toLowerCase();
            const firstToken = (norm.split(/\s+/)[0] || '').toLowerCase();
            return firstLine === want || firstToken === want;
        });
        if (btns.length) {
            btns.sort((a, b) => {
                const ar = a.getBoundingClientRect(), br = b.getBoundingClientRect();
                return (ar.top - br.top) || (ar.left - br.left);
            });
            return btns[0];
        }
    }
    return null;
}
function aiFieldCode(name) {
    const b = aiFieldBtn(name);
    if (!b) return null;
    const want = String(name || '').trim().toUpperCase();
    const lines = String(b.innerText || '').trim().split('\n').map(s => s.trim()).filter(Boolean);
    for (const line of lines) {
        const up = line.toUpperCase();
        const mPref = new RegExp('^' + want + '\\s+([A-Z]{3})(?![A-Z])').exec(up);
        if (mPref) return mPref[1];
        const mCode = /^([A-Z]{3})\b/.exec(up);
        if (mCode && mCode[1] !== want) return mCode[1];
    }
    const flat = String(b.innerText || '').trim().replace(/\s+/g, ' ').toUpperCase();
    const mFlat = new RegExp('^' + want + '\\s+([A-Z]{3})(?![A-Z])').exec(flat);
    if (mFlat) return mFlat[1];
    const mParen = /\(([A-Z]{3})\)/.exec(flat);
    return mParen ? mParen[1] : null;
}
function aiSearchInput(btn) {
    const bt = btn ? btn.getBoundingClientRect() : null;
    const ok = el => el.tagName === 'INPUT' && visEl(el) && !isInsideChromeLandmark(el) &&
        !['hidden', 'checkbox', 'radio'].includes(el.type) &&
        el.getBoundingClientRect().width > 20 && el.getBoundingClientRect().height > 12;
    const a = document.activeElement;
    if (a && ok(a)) return a;
    let inputs = queryAllDeep(document).filter(ok);
    if (bt) {
        inputs = inputs.filter(el => el.getBoundingClientRect().top >= bt.top - 8)
            .sort((p, q) => Math.abs(p.getBoundingClientRect().top - bt.bottom) -
                            Math.abs(q.getBoundingClientRect().top - bt.bottom));
    }
    return inputs.length ? inputs[0] : null;
}
"""

IG_FIELD_JS = r"""
function igRoot(role) {
    const cls = 'search-widget-form-body__' + role;
    const c = queryAllDeep(document).filter(el => {
        if (isInsideChromeLandmark(el) || !el.classList || !el.classList.contains(cls)) return false;
        if (el.closest && (el.closest('.header') || el.closest('.swiper-slide') || el.closest('.launcher-anchor'))) return false;
        return visEl(el);
    });
    if (!c.length) return null;
    c.sort((a, b) => {
        const af = a.classList.contains('focused') ? 1 : 0;
        const bf = b.classList.contains('focused') ? 1 : 0;
        if (bf !== af) return bf - af;
        const ar = a.getBoundingClientRect();
        const br = b.getBoundingClientRect();
        return (ar.top - br.top) || (ar.left - br.left);
    });
    return c[0];
}
function igCodeFromDataValue(el) {
    if (!el || !el.getAttribute) return null;
    const raw = el.getAttribute('data-value');
    if (!raw) return null;
    try {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') {
            const c = String(parsed.stationCode || parsed.cityCode || parsed.macCode || '').trim().toUpperCase();
            if (/^[A-Z]{3}$/.test(c)) return c;
        }
    } catch (e) {}
    return null;
}
function igValue(role) {
    const root = igRoot(role);
    if (!root) return null;
    for (const inp of Array.from(root.querySelectorAll('input[data-value]'))) {
        const c = igCodeFromDataValue(inp);
        if (c) return c;
    }
    const field = root.querySelector('.booking-widget-field');
    const aria = field ? String(field.getAttribute('aria-label') || '').trim() : '';
    const ariaMatch = /\b([A-Z]{3})\b(?:\s+Selected)?$/i.exec(aria) || /(?:sourceCity|destinationCity)\s+[A-Za-z\s]+?\b([A-Z]{3})\b/i.exec(aria);
    if (ariaMatch) return ariaMatch[1].toUpperCase();

    const filled = root.querySelector('.value-wrapper .label_middle.filled') || root.querySelector('.value-wrapper');
    const t = filled ? String(filled.innerText || '').trim().replace(/\s+/g, ' ') : '';
    const m = /,\s*([A-Za-z]{3})\s*$/.exec(t);
    if (m) return m[1].toUpperCase();
    const bare = /\b([A-Z]{3})\b/.exec(t);
    return bare ? bare[1].toUpperCase() : null;
}
function igRows(root) {
    if (!root) return [];
    const pop = root.querySelector('.bw-popover__content') || root.closest('.popover__wrapper') || root;
    const primary = Array.from(pop.querySelectorAll('.airport-suggestions-wrapper .city-selection__list-item, .city-selection__list-item, .city-selection__list-item-wrapper.normal-city-wrapper')).filter(visEl);
    if (primary.length) {
        primary.sort((a, b) => {
            const an = a.closest('.nearest-airports-wrapper') ? 1 : 0;
            const bn = b.closest('.nearest-airports-wrapper') ? 1 : 0;
            return an - bn;
        });
        return primary;
    }
    return Array.from(pop.querySelectorAll('.city-selection__list-item-wrapper, [role="option"]')).filter(visEl);
}
function igRowCode(el) {
    const right = el.querySelector && el.querySelector('.city-selection__list-item--info__right');
    const rt = right ? String(right.innerText || '').trim().toUpperCase() : '';
    if (/^[A-Z]{3}$/.test(rt)) return rt;
    const lines = String(el.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
    if (lines.length) {
        const last = lines[lines.length - 1].toUpperCase();
        if (/^[A-Z]{3}$/.test(last)) return last;
    }
    const m = /\b([A-Z]{3})\b/.exec(String(el.innerText || '').toUpperCase());
    return m ? m[1] : '';
}
"""


def _js_tpl(template: str, **values) -> str:
    """Fill a JS template: __SHADOW__/__COMMON__/__AIPANES__ snippets + JSON-encoded __KEY__ values."""
    out = (
        template.replace("__SHADOW__", SHADOW_WALKER_JS)
        .replace("__COMMON__", DATEPICK_COMMON_JS)
        .replace("__AIPANES__", AI_PANES_JS)
        .replace("__AIFIELD__", AI_FIELD_JS)
        .replace("__IGFIELD__", IG_FIELD_JS)
    )
    for key, val in values.items():
        out = out.replace(f"__{key}__", json.dumps(val))
    return out


def _matches_day_month(text: str, month: int, day: int) -> bool:
    """Year-less match such as '15 Jan', '15th January', 'Jan 15' (used when a field omits the year)."""
    if not text:
        return False
    norm = re.sub(r"\s+", " ", text).strip().lower()
    mon = _MONTH_ABBR[month - 1]
    pat_dm = rf"(?<!\d){day}(?:st|nd|rd|th)?\s+{mon}[a-z]*\b"
    pat_md = rf"\b{mon}[a-z]*\.?\s+{day}(?:st|nd|rd|th)?(?!\d)"
    return bool(re.search(pat_dm, norm) or re.search(pat_md, norm))


def _to_24h(raw_time: str) -> str:
    m12 = TIME_12_RE.search(raw_time)
    if m12:
        hr = int(m12.group(1))
        mn = int(m12.group(2))
        ampm = m12.group(3).upper()
        if ampm == "PM" and hr != 12:
            hr += 12
        elif ampm == "AM" and hr == 12:
            hr = 0
        return f"{hr:02d}:{mn:02d}"
    m24 = TIME_24_RE.search(raw_time)
    if m24:
        return f"{int(m24.group(1)):02d}:{int(m24.group(2)):02d}"
    return raw_time


# ---------------------------------------------------------------------------
# Airline names for cards that carry no flight number (Skyscanner).
# A Skyscanner card shows the carrier as a small logo (<img alt="IndiGo" src=".../airlines/.../6E.png">) and/or a
# short text label, never "6E 123", so the flight-number regex finds nothing. Signals are tried in this order:
#   1. logo <img>: alt text, else the IATA code in the logo URL
#   2. aria-label / title / svg <title> text inside the card
#   3. a known airline name anywhere in the card text
# ---------------------------------------------------------------------------
AIRLINE_BY_IATA = {
    "6E": "IndiGo", "AI": "Air India", "IX": "Air India Express", "QP": "Akasa Air", "SG": "SpiceJet",
    "UK": "Vistara", "9I": "Alliance Air", "S5": "Star Air", "I5": "AIX Connect", "G8": "Go First", "2T": "TruJet",
    "EK": "Emirates", "QR": "Qatar Airways", "EY": "Etihad Airways", "SQ": "Singapore Airlines", "TR": "Scoot",
    "AK": "AirAsia", "MH": "Malaysia Airlines", "TG": "Thai Airways", "LH": "Lufthansa", "BA": "British Airways",
    "AF": "Air France", "KL": "KLM", "TK": "Turkish Airlines", "CX": "Cathay Pacific", "SV": "Saudia",
    "GF": "Gulf Air", "WY": "Oman Air", "G9": "Air Arabia", "FZ": "flydubai", "UL": "SriLankan Airlines",
    "QF": "Qantas", "VS": "Virgin Atlantic", "ET": "Ethiopian Airlines", "KU": "Kuwait Airways", "VJ": "VietJet Air",
}
_AIRLINE_CANON = {n.lower(): n for n in [*AIRLINE_BY_IATA.values(), "Fly91", "FlyBig"]}
_AIRLINE_CANON.update({"akasa": "Akasa Air", "air asia": "AirAsia"})   # spelling variants -> canonical name
_AIRLINE_NAME_RE = re.compile(
    r"(?<![A-Za-z])(" + "|".join(re.escape(n) for n in sorted(_AIRLINE_CANON, key=len, reverse=True)) + r")(?![A-Za-z])",
    re.IGNORECASE,
)
_LOGO_IATA_RE = re.compile(
    r"/airlines?/(?:[^/\s]+/)*([A-Za-z0-9]{2})(?:\.(?:png|svg|jpe?g|webp|gif)|[?_/@&\s]|$)", re.IGNORECASE
)
_GENERIC_ALT_RE = re.compile(
    r"^(?:logo|image|icon|flight|airline|airlines|carrier|skyscanner|arrow|multiple airlines|multiple carriers|"
    r"various airlines)$|\b(?:bag|baggage|cabin|included|fare|price|stops?|filter|sort|info|wi-?fi|meal|seat)\b",
    re.IGNORECASE,
)


def _known_airlines(text: str):
    """Known airline names found in `text`, canonical spelling, in order of appearance, no duplicates."""
    out = []
    for m in _AIRLINE_NAME_RE.finditer(str(text or "")):
        name = _AIRLINE_CANON[m.group(1).lower()]
        if name not in out:
            out.append(name)
    return out


def _clean_carrier(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip(" .,:;|-")
    t = re.sub(r"^(?:operated by|operating carrier|airline|carrier)\s*:?\s*", "", t, flags=re.IGNORECASE)
    return re.sub(r"\s+(?:airline\s+)?logo$", "", t, flags=re.IGNORECASE).strip()


def _plausible_carrier(name: str) -> bool:
    if not (2 <= len(name) <= 40) or len(name.split()) > 4:
        return False
    if not re.search(r"[A-Za-z]{2}", name) or re.search(r"[₹$€£]|\d{1,2}:\d{2}", name):
        return False
    return not _GENERIC_ALT_RE.search(name)


def _carriers_from_card(imgs, labels, text: str):
    """Airline name(s) for one result card (several for a multi-airline itinerary); [] when nothing is found."""
    found = []

    def add(name):
        if name and name.lower() not in {f.lower() for f in found}:
            found.append(name)

    for im in imgs or []:
        src = str(im.get("src") or "")
        alt = _clean_carrier(im.get("alt") or im.get("title") or "")
        m = _LOGO_IATA_RE.search(src)
        code = m.group(1).upper() if m else ""
        # An alt text that is not a known airline is only trusted when the image URL itself says it is an airline logo.
        logo_like = bool(code) or "airline" in src.lower() or "logo" in src.lower()
        known = _known_airlines(alt)
        if known:
            add(known[0])
        elif logo_like and _plausible_carrier(alt):
            add(alt)
        elif code in AIRLINE_BY_IATA:
            add(AIRLINE_BY_IATA[code])
    if found:
        return found
    for label in labels or []:
        for name in _known_airlines(label):
            add(name)
    if found:
        return found
    for name in _known_airlines(text):
        add(name)
    return found


class FlightFareAgent:
    # Concurrent browsers are stopped from being throttled when their windows overlap on screen.
    CHROME_BG_FLAGS = (
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-background-timer-throttling",
    )
    # Slowest / most interactive sources first so they get a head start; launches are staggered (zendriver picks a
    # free debug port with a bind-then-close, which two simultaneous launches could race on).
    PARALLEL_ORDER = ("Air India Direct", "IndiGo", "MakeMyTrip", "Air India Express", "Skyscanner")
    PARALLEL_STAGGER_S = 0.7

    def __init__(self, origin: str, dest: str, date_iso: str):
        self.origin = origin.upper()
        self.dest = dest.upper()
        self.dt = datetime.strptime(date_iso, "%Y-%m-%d")
        self.iso_date = self.dt.strftime("%Y-%m-%d")
        self.yymmdd = self.dt.strftime("%y%m%d")
        self.ddmmyyyy = self.dt.strftime("%d/%m/%Y")
        self.day_str = str(self.dt.day)
        self.day_padded = self.dt.strftime("%d")
        self.month_year = self.dt.strftime("%B %Y")
        self.short_month_year = self.dt.strftime("%b %Y")
        self.month_name = self.dt.strftime("%B")
        self.short_month_name = self.dt.strftime("%b")

    async def _cdp_click(self, page, x: float, y: float):
        await page.send(cdp_input.dispatch_mouse_event(type_="mouseMoved", x=float(x), y=float(y)))
        await page.send(cdp_input.dispatch_mouse_event(
            type_="mousePressed", x=float(x), y=float(y),
            button=cdp_input.MouseButton.LEFT, click_count=1
        ))
        await page.send(cdp_input.dispatch_mouse_event(
            type_="mouseReleased", x=float(x), y=float(y),
            button=cdp_input.MouseButton.LEFT, click_count=1
        ))

    async def _type_text(self, page, text: str):
        await page.send(cdp_input.insert_text(text))

    async def _dismiss_banner(self, page):
        """
        Dismiss a cookie/consent/pop-up using EXACT visible-text matching only (no fuzzy search).
        Generic words such as "Close"/"OK" are only clicked when the button sits inside a dialog/popup/
        cookie container, so they can never hit the booking widget or an unrelated link.
        """
        try:
            target = await page.evaluate(_js_tpl(r"""(() => {
                __SHADOW__
                __COMMON__
                const SAFE = ['accept all', 'accept all cookies', 'accept', 'accept cookies', 'allow all',
                              'allow all cookies', 'allow', 'got it', 'i agree', 'agree', 'i understand'];
                const DIALOG_ONLY = ['close', 'ok', 'okay', 'no thanks', 'not now', 'maybe later', '×', '✕'];
                const label = el => String(el.innerText || el.getAttribute('aria-label') || '')
                    .trim().toLowerCase().replace(/\s+/g, ' ');
                const inPopup = el => !!el.closest(
                    '[role="dialog"], [aria-modal="true"], [class*="cookie" i], [id*="cookie" i], ' +
                    '[class*="consent" i], [id*="consent" i], [class*="popup" i], [class*="modal" i], [class*="banner" i]');
                const btns = queryAllDeep(document).filter(el => {
                    if (!(el.tagName === 'BUTTON' || el.tagName === 'A' || el.getAttribute('role') === 'button')) return false;
                    if (el.disabled || !visEl(el)) return false;
                    const t = label(el);
                    if (!t || t.length > 24) return false;
                    return SAFE.includes(t) || (DIALOG_ONLY.includes(t) && inPopup(el));
                });
                if (btns.length === 0) return null;
                btns.sort((a, b) => (SAFE.includes(label(b)) ? 1 : 0) - (SAFE.includes(label(a)) ? 1 : 0));
                const c = getCenterCoords(btns[0]);
                return c ? {x: c.x, y: c.y, txt: label(btns[0])} : null;
            })()"""))
            if target:
                logger.debug(f"Dismissing banner button {target.get('txt')!r}")
                await self._cdp_click(page, target["x"], target["y"])
                await page.wait(0.6)
        except Exception as exc:
            logger.debug(f"Banner dismissal skipped: {exc}")

    async def _scroll_page(self, page, passes: int = 5, step: int = 650, on_step=None):
        """Scroll down in steps; `on_step` (async, optional) runs before the first scroll and after each one."""
        behavior, settle, tail = ("instant", SCROLL_SETTLE_S, 0.25) if ADAPTIVE_WAITS else ("smooth", 0.75, 0.4)
        if on_step:
            await on_step()
        for _ in range(passes):
            await page.evaluate(f"(() => {{ window.scrollBy({{top: {step}, behavior: '{behavior}'}}); }})()")
            await page.wait(settle)
            if on_step:
                await on_step()
        await page.evaluate("(() => { window.scrollTo({top: 0, behavior: 'instant'}); })()")
        await page.wait(tail)

    async def _collect_scrolling(self, page, extractor, passes: int = 5, step: int = 650):
        """
        Run `extractor()` (async, returns row dicts) at every scroll position and merge the results.
        Needed for virtualized result lists that only keep the currently visible cards in the DOM.
        """
        merged = {}

        async def _snap():
            try:
                rows = await extractor()
            except Exception as exc:
                logger.debug(f"Extraction snapshot failed: {exc}")
                return
            for r in rows or []:
                key = (r["Source"], r["Flight"], r["Departure"], r["Arrival"], r["Fare_INR"])
                merged.setdefault(key, r)

        await self._scroll_page(page, passes=passes, step=step, on_step=_snap)
        return sorted(merged.values(), key=lambda r: r["Fare_INR"])

    async def _wait_until(self, page, probe, max_wait: float, settle: float = 2.0, label: str = "page"):
        """
        Drop-in for a fixed `await page.wait(max_wait)` on a results page.
        `probe()` (async) returns how many results the page currently shows (0 = nothing yet). Returns as soon as
        that number is > 0 and has not changed for `settle` seconds; never waits longer than `max_wait`.
        """
        if not ADAPTIVE_WAITS:
            await page.wait(max_wait)
            return False
        loop = asyncio.get_running_loop()
        start = loop.time()
        last, stable_since = 0, 0.0
        while loop.time() - start < max_wait:
            try:
                val = await probe()
            except Exception as exc:
                logger.debug(f"[{label}] readiness probe failed: {exc}")
                val = 0
            now = loop.time()
            if val:
                if val != last:
                    last, stable_since = val, now
                if now - stable_since >= settle:
                    logger.info(f"[{label}] results ready after {now - start:.1f}s (count={val}, cap {max_wait:.0f}s)")
                    return True
            else:
                last = 0
            remaining = max_wait - (loop.time() - start)
            if remaining <= 0:
                break
            await page.wait(min(POLL_INTERVAL_S, remaining))
        logger.info(f"[{label}] no stable results within {max_wait:.0f}s; continuing (last count={last})")
        return False

    @staticmethod
    def _row_probe(extractor):
        """Readiness probe = number of rows the page's own extractor would return right now."""
        async def probe():
            return len(await extractor())
        return probe

    async def _wait_for_results_after_click(self, browser, page, tabs_before, extractor, max_wait, label):
        """Same as _wait_until, but the results may open in a new tab after the Search click (Air India, IndiGo)."""
        state = {"page": page}

        async def probe():
            cur = state["page"]
            if cur is page and len(browser.tabs) > tabs_before:
                cur = state["page"] = browser.tabs[-1]
                try:
                    await cur.bring_to_front()
                except Exception as exc:
                    logger.debug(f"[{label}] bring_to_front failed: {exc}")
            return len(await extractor(cur))

        return await self._wait_until(page, probe, max_wait, settle=2.0, label=label)

    def _date_in_url(self, url: str) -> bool:
        u = unquote(url or "")
        if self.iso_date in u or self.ddmmyyyy in u:
            return True
        return bool(re.search(rf"/{self.yymmdd}(?:/|\?|$)", u))

    async def _verify_results_page(self, page, portal: str) -> bool:
        """
        Confirm the loaded results page is really for the requested route AND date.
        Route: both IATA codes as whole words in the page text, or both present in the URL.
        Date : the requested date encoded in the URL, or shown as a full date in the page text.
        """
        try:
            info = await page.evaluate(_js_tpl(r"""(() => {
                const body = (document.body && document.body.innerText) ? String(document.body.innerText) : '';
                const reO = new RegExp('\\b' + __ORIGIN__ + '\\b');
                const reD = new RegExp('\\b' + __DEST__ + '\\b');
                const dateRe = /\b(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s*)?\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(?:\d{4}|\d{2})\b/gi;
                return {
                    url: window.location.href,
                    routeInBody: reO.test(body) && reD.test(body),
                    dates: (body.match(dateRe) || []).slice(0, 40)
                };
            })()""", ORIGIN=self.origin, DEST=self.dest)) or {}
        except Exception as exc:
            logger.warning(f"[{portal}] Could not verify route/date on results page: {exc}")
            return False

        url = info.get("url") or ""
        url_up = unquote(url).upper()
        route_ok = bool(info.get("routeInBody")) or (self.origin in url_up and self.dest in url_up)
        date_ok = self._date_in_url(url) or self._mmt_verify_displayed_date(info.get("dates") or [])
        logger.info(f"[{portal}] Results-page check: route_ok={route_ok} date_ok={date_ok} url={url[:140]}")
        if not (route_ok and date_ok):
            logger.warning(
                f"[{portal}] Results page does not confirm {self.origin}->{self.dest} on {self.iso_date}; "
                f"discarding results to avoid wrong-date fares."
            )
        return route_ok and date_ok

    async def _log_page_diag(self, page, portal_name: str):
        try:
            info = await page.evaluate(f"""(() => {{
                {SHADOW_WALKER_JS}
                const controls = queryAllDeep(document).filter(el => {{
                    if (isInsideChromeLandmark(el)) return false;
                    const r = el.getBoundingClientRect();
                    const s = window.getComputedStyle(el);
                    if (r.width < 20 || r.height < 14 || s.visibility === 'hidden' || s.display === 'none') return false;
                    return ['BUTTON', 'INPUT', 'LABEL'].includes(el.tagName);
                }}).slice(0, 18).map(el => ({{
                    tag: el.tagName,
                    txt: String(el.innerText || el.value || el.placeholder || el.getAttribute('aria-label') || '').trim().replace(/\\n/g, ' ').slice(0, 45)
                }}));
                return {{
                    url: window.location.href,
                    title: document.title,
                    controls
                }};
            }})()""")
            logger.info(
                f"[{portal_name}] Diag URL={info.get('url')} | Title={info.get('title')!r} | Controls={info.get('controls')}"
            )
        except Exception as exc:
            logger.warning(f"[{portal_name}] Diag failed: {exc}")

    async def _extract_cards(self, page, source_name: str, default_flight: str, allow_nested: bool = False,
                             capture_carriers: bool = False):
        """
        capture_carriers: additionally read each card's logo <img> (alt/src), aria-labels and svg <title>s so the
        airline can be named when the card has no flight number (Skyscanner). Off by default: other sources are
        extracted exactly as before.
        """
        allow_nested_js = "true" if allow_nested else "false"
        capture_js = "true" if capture_carriers else "false"
        raw = await page.evaluate(f"""(() => {{
            {SHADOW_WALKER_JS}
            const allowNested = {allow_nested_js};
            const captureCarriers = {capture_js};
            const pack = el => {{
                const text = String(el.innerText || '').trim();
                if (!captureCarriers) return text;
                const imgs = Array.from(el.querySelectorAll('img')).slice(0, 12).map(i => {{
                    const urls = [i.currentSrc, i.getAttribute('src'), i.getAttribute('data-src'), i.getAttribute('srcset')]
                        .map(u => String(u || '')).filter(u => u && !u.startsWith('data:'));
                    return {{
                        alt: String(i.getAttribute('alt') || '').trim().slice(0, 80),
                        title: String(i.getAttribute('title') || '').trim().slice(0, 80),
                        src: urls.join(' ').slice(0, 400)
                    }};
                }});
                const labels = [];
                for (const n of el.querySelectorAll('[aria-label], [title], svg title')) {{
                    if (n.tagName === 'IMG') continue;
                    const v = String(n.tagName.toLowerCase() === 'title' ? n.textContent
                        : (n.getAttribute('aria-label') || n.getAttribute('title') || '')).trim();
                    if (v && v.length <= 200) labels.push(v);
                    if (labels.length >= 24) break;
                }}
                return {{text: text, imgs: imgs, labels: labels}};
            }};
            const timeRe = /\\b(?:([01]?\\d|2[0-3]):[0-5]\\d|(1[0-2]|0?[1-9]):[0-5]\\d\\s*(?:AM|PM))\\b/i;
            const fareRe = /(?:(?:₹|INR\\s?)\\s?[1-9]\\d{{0,2}}(?:,\\d{{2,3}})+|(?:₹|INR\\s?)\\s?[1-9]\\d{{3,}}|\\b[1-9]\\d{{0,2}}(?:,\\d{{2,3}})+\\b)/i;
            const els = queryAllDeep(document).filter(el => {{
                const tag = el.tagName;
                if (!['DIV', 'LI', 'ARTICLE', 'SECTION', 'TR'].includes(tag) && !tag.startsWith('AI-PB-')) return false;
                const r = el.getBoundingClientRect();
                if (r.width < 200 || r.height < 36 || r.height > 1400) return false;
                const txt = String(el.innerText || '').trim();
                if (!txt || txt.length > 3800) return false;
                return timeRe.test(txt) && fareRe.test(txt);
            }});
            const out = [];
            for (const el of els) {{
                if (allowNested) {{
                    out.push(pack(el));
                    continue;
                }}
                const r = el.getBoundingClientRect();
                const inner = Array.from(el.querySelectorAll('div, li, article, tr'));
                const hasNested = inner.some(c => {{
                    const cr = c.getBoundingClientRect();
                    if (!(cr.height >= 36 && cr.height < r.height - 15)) return false;  // cheap test first
                    const ct = String(c.innerText || '').trim();
                    return timeRe.test(ct) && fareRe.test(ct);
                }});
                if (!hasNested) out.push(pack(el));
            }}
            return out;
        }})()""")

        rows = []
        seen = set()
        unresolved_logged = 0
        for item in raw or []:
            if isinstance(item, dict):
                block, imgs, labels = item.get("text", ""), item.get("imgs") or [], item.get("labels") or []
            else:
                block, imgs, labels = item, [], []
            lines = [re.sub(r"\s+", " ", l).strip() for l in block.splitlines() if l.strip()]
            joined = " | ".join(lines)

            raw_times = [m.group(0) for m in RAW_TIME_RE.finditer(joined)]
            times = [_to_24h(t) for t in raw_times]

            fare = _pick_ticket_fare(joined)

            flights = FLIGHT_NO_RE.findall(joined)
            if len(times) < 2 or fare is None:
                continue
            if flights:
                flight_label = flights[0].replace(" ", "").upper()
            else:
                flight_label = default_flight
                if capture_carriers:
                    carriers = _carriers_from_card(imgs, labels, joined)
                    if carriers:
                        flight_label = " + ".join(carriers)
                    elif unresolved_logged < 2:
                        unresolved_logged += 1
                        logger.debug(
                            f"[{source_name}] airline not resolved for card {joined[:100]!r} | "
                            f"imgs={imgs[:3]} | labels={labels[:4]}"
                        )
            row = {
                "Source": source_name,
                "Flight": flight_label,
                "Route": f"{self.origin}->{self.dest}",
                "Date": self.iso_date,
                "Departure": times[0],
                "Arrival": times[1],
                "Fare_INR": fare,
                "Raw_Summary": joined[:180],
            }
            key = (row["Source"], row["Flight"], row["Departure"], row["Arrival"], row["Fare_INR"])
            if key not in seen:
                seen.add(key)
                rows.append(row)
        rows.sort(key=lambda r: r["Fare_INR"])
        return rows

    @staticmethod
    def _parse_month_year_text(text: str):
        if not text:
            return None
        cleaned = re.sub(r"\s+", " ", text).strip()
        for fmt in ("%B %Y", "%b %Y"):
            try:
                dt = datetime.strptime(cleaned, fmt)
                return dt.year, dt.month
            except ValueError:
                continue
        m = re.search(
            r"\b(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{4})\b",
            cleaned,
            re.IGNORECASE,
        )
        if not m:
            return None
        mon_str, yr_str = m.group(1), m.group(2)
        for fmt in ("%B %Y", "%b %Y"):
            try:
                dt = datetime.strptime(f"{mon_str} {yr_str}", fmt)
                return dt.year, dt.month
            except ValueError:
                continue
        return None

    @staticmethod
    def _date_matches_target(text: str, year: int, month: int, day: int) -> bool:
        if not text:
            return False
        norm = re.sub(r"\s+", " ", text).strip()
        target_iso = datetime(year, month, day).strftime("%Y-%m-%d")

        for m in re.finditer(r"\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b", norm):
            try:
                if datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).strftime("%Y-%m-%d") == target_iso:
                    return True
            except ValueError:
                pass

        for m in re.finditer(r"\b(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})\b", norm):
            d_val, m_val, y_raw = int(m.group(1)), int(m.group(2)), m.group(3)
            y_val = int(y_raw) if len(y_raw) == 4 else (2000 + int(y_raw) if int(y_raw) < 70 else 1900 + int(y_raw))
            try:
                if datetime(y_val, m_val, d_val).strftime("%Y-%m-%d") == target_iso:
                    return True
            except ValueError:
                pass

        month_map = {
            "jan": 1, "january": 1,
            "feb": 2, "february": 2,
            "mar": 3, "march": 3,
            "apr": 4, "april": 4,
            "may": 5,
            "jun": 6, "june": 6,
            "jul": 7, "july": 7,
            "aug": 8, "august": 8,
            "sep": 9, "sept": 9, "september": 9,
            "oct": 10, "october": 10,
            "nov": 11, "november": 11,
            "dec": 12, "december": 12,
        }
        for m in re.finditer(
            r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s*,?\s*(\d{2,4})\b",
            norm,
            re.IGNORECASE,
        ):
            d_val = int(m.group(1))
            m_val = month_map.get(m.group(2).lower())
            y_raw = m.group(3)
            y_val = int(y_raw) if len(y_raw) == 4 else (2000 + int(y_raw) if int(y_raw) < 70 else 1900 + int(y_raw))
            if m_val:
                try:
                    if datetime(y_val, m_val, d_val).strftime("%Y-%m-%d") == target_iso:
                        return True
                except ValueError:
                    pass

        for m in re.finditer(
            r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(\d{1,2})(?:st|nd|rd|th)?\s*,?\s*(\d{2,4})\b",
            norm,
            re.IGNORECASE,
        ):
            m_val = month_map.get(m.group(1).lower())
            d_val = int(m.group(2))
            y_raw = m.group(3)
            y_val = int(y_raw) if len(y_raw) == 4 else (2000 + int(y_raw) if int(y_raw) < 70 else 1900 + int(y_raw))
            if m_val:
                try:
                    if datetime(y_val, m_val, d_val).strftime("%Y-%m-%d") == target_iso:
                        return True
                except ValueError:
                    pass

        return False

    # ----------------- 1. AIR INDIA DIRECT -----------------

    async def _ai_field_code(self, page, field_name: str):
        code = await page.evaluate(_js_tpl(r"""(() => {
            __SHADOW__
            __COMMON__
            __AIFIELD__
            return aiFieldCode(__FNAME__);
        })()""", FNAME=field_name.lower()))
        return str(code).upper() if code else None

    async def _ai_field_has_code(self, page, field_name: str, code: str) -> bool:
        return (await self._ai_field_code(page, field_name)) == code.upper()

    async def _ai_select_city(self, page, field_name: str, code: str) -> bool:
        fname = field_name.lower()
        code = code.upper()
        tpl_kw = dict(FNAME=fname, CODE=code)

        def _tpl(body: str, **extra):
            return _js_tpl(body.replace("__AIFIELD__", AI_FIELD_JS), **{**tpl_kw, **extra})

        for attempt in range(3):
            if await self._ai_field_has_code(page, field_name, code):
                logger.info(f"[Air India] {field_name} already = {code}")
                return True
            logger.info(f"[Air India] Selecting {field_name} = {code} (attempt {attempt + 1})...")

            btn_box = await page.evaluate(_tpl(r"""(() => {
                __SHADOW__
                __COMMON__
                __AIFIELD__
                const b = aiFieldBtn(__FNAME__);
                if (!b) return null;
                b.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
                const r = b.getBoundingClientRect();
                const c = getCenterCoords(b);
                return c ? {x: c.x, y: c.y, left: r.left, right: r.right, top: r.top, bottom: r.bottom} : null;
            })()"""))
            if not btn_box:
                logger.warning(f"[Air India] {field_name} button not found (attempt {attempt + 1})")
                await page.wait(1.0)
                continue

            async def _find_input():
                return await page.evaluate(_tpl(r"""(() => {
                    __SHADOW__
                    __COMMON__
                    __AIFIELD__
                    const box = __BTNBOX__;
                    const ok = el => el.tagName === 'INPUT' && visEl(el) && !isInsideChromeLandmark(el) &&
                        !['hidden', 'checkbox', 'radio'].includes(el.type) &&
                        el.getBoundingClientRect().width > 20 && el.getBoundingClientRect().height > 12;
                    const cands = queryAllDeep(document).filter(ok);
                    if (!cands.length) return null;
                    cands.sort((a, b) => {
                        const ar = a.getBoundingClientRect(), br = b.getBoundingClientRect();
                        const aNear = (ar.bottom >= box.top - 10 && ar.top <= box.bottom + 260 &&
                                       ar.right >= box.left - 180 && ar.left <= box.right + 260) ? 0 : 1;
                        const bNear = (br.bottom >= box.top - 10 && br.top <= box.bottom + 260 &&
                                       br.right >= box.left - 180 && br.left <= box.right + 260) ? 0 : 1;
                        if (aNear !== bNear) return aNear - bNear;
                        const aAct = document.activeElement === a ? 0 : 1;
                        const bAct = document.activeElement === b ? 0 : 1;
                        if (aAct !== bAct) return aAct - bAct;
                        const ad = Math.hypot((ar.left + ar.width / 2) - box.x, (ar.top + ar.height / 2) - box.y);
                        const bd = Math.hypot((br.left + br.width / 2) - box.x, (br.top + br.height / 2) - box.y);
                        return ad - bd;
                    });
                    const inp = cands[0];
                    inp.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'instant'});
                    const r = inp.getBoundingClientRect();
                    return {
                        x: Math.round(r.left + r.width / 2),
                        y: Math.round(r.top + r.height / 2),
                        bottom: r.bottom
                    };
                })()""", BTNBOX=btn_box))

            inp = await _find_input()
            if not inp:
                await self._cdp_click(page, btn_box["x"], btn_box["y"])
                await page.wait(0.7)
                inp = await _find_input()
            if not inp:
                logger.warning(f"[Air India] No search input appeared for {field_name} (attempt {attempt + 1})")
                continue

            await self._cdp_click(page, inp["x"], inp["y"])
            await page.wait(0.2)
            await page.evaluate(_tpl(r"""(() => {
                __SHADOW__
                __COMMON__
                __AIFIELD__
                const box = __BTNBOX__;
                const ok = el => el.tagName === 'INPUT' && visEl(el) && !isInsideChromeLandmark(el) &&
                    !['hidden', 'checkbox', 'radio'].includes(el.type);
                const el = (document.activeElement && ok(document.activeElement))
                    ? document.activeElement
                    : queryAllDeep(document).find(ok);
                if (!el) return;
                el.focus();
                const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
                if (nativeSetter) nativeSetter.call(el, '');
                else el.value = '';
                el.dispatchEvent(new Event('input', {bubbles: true}));
                el.dispatchEvent(new Event('change', {bubbles: true}));
            })()""", BTNBOX=btn_box))
            await page.wait(0.15)
            await self._type_text(page, code)
            await page.wait(1.3)

            opt = await page.evaluate(_tpl(r"""(() => {
                __SHADOW__
                __COMMON__
                __AIFIELD__
                const code = __CODE__;
                const startRe = new RegExp('^' + code + '(?:\\b|,|\\s|\\()', 'i');
                const parenRe = new RegExp('\\(' + code + '\\)', 'i');
                const tokRe = new RegExp('(^|[^A-Za-z0-9])' + code + '([^A-Za-z0-9]|$)', 'i');
                const matches = queryAllDeep(document).filter(el => {
                    if (['INPUT', 'SCRIPT', 'STYLE', 'BODY', 'HTML', 'A', 'U', 'SECTION', 'SVG', 'PATH'].includes(el.tagName.toUpperCase())) return false;
                    if (isInsideChromeLandmark(el) || !visEl(el)) return false;
                    if (el.closest && el.closest('a')) return false;
                    if (el.tagName === 'BUTTON' && /^(from|to)\b/i.test(String(el.innerText || '').trim())) return false;
                    if (el.querySelector && el.querySelector('button[aria-label*="Swap" i]')) return false;
                    if (el.closest && el.closest('button[aria-label*="Swap" i]')) return false;
                    const r = el.getBoundingClientRect();
                    if (r.width < 80 || r.height < 24 || r.height > 120) return false;
                    const txt = String(el.innerText || '').trim().replace(/\s+/g, ' ');
                    if (!txt || txt.length > 160) return false;
                    if (/^(from|to)\b/i.test(txt) || /swap with origin|from\s+to/i.test(txt)) return false;
                    return startRe.test(txt) || parenRe.test(txt) || tokRe.test(txt);
                });
                const leaves = matches.filter(el => !matches.some(o => o !== el && el.contains(o)));
                const pool = leaves.length ? leaves : matches;
                const score = el => {
                    const t = String(el.innerText || '').trim().replace(/\s+/g, ' ');
                    return (startRe.test(t) ? 8 : 0) +
                           (parenRe.test(t) ? 5 : 0) +
                           (el.tagName === 'BUTTON' ? 3 : (['LI', 'DIV'].includes(el.tagName) ? 2 : 0)) +
                           (/(^|\s)(option|suggest|dropdown|city|airport|list)/i.test(String(el.className || '')) ? 2 : 0);
                };
                pool.sort((a, b) => (score(b) - score(a)) ||
                                    (a.getBoundingClientRect().top - b.getBoundingClientRect().top));
                if (!pool.length) return null;
                const pick = pool[0];
                pick.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
                const c = getCenterCoords(pick);
                return c ? {x: c.x, y: c.y, txt: String(pick.innerText || '').trim().replace(/\s+/g, ' ')} : null;
            })()"""))

            if opt:
                logger.info(f"[Air India] Clicking option for {field_name}: {opt.get('txt')}")
                await self._cdp_click(page, opt["x"], opt["y"])
                await page.wait(0.9)
            else:
                logger.warning(f"[Air India] No dropdown option for {code} found (attempt {attempt + 1})")

            got = await self._ai_field_code(page, field_name)
            if got == code:
                return True
            logger.warning(f"[Air India] {field_name} shows {got!r}, expected {code} (attempt {attempt + 1})")

        logger.error(f"[Air India] Could not confirm {field_name} = {code} after 3 attempts.")
        return False

    async def _ai_confirm_date(self, page) -> bool:
        confirm = await page.evaluate(_js_tpl(r"""(() => {
            __SHADOW__
            __COMMON__
            const WORDS = ['confirm', 'done', 'apply', 'ok', 'select'];
            const label = el => String(el.innerText || el.getAttribute('aria-label') || '').trim().toLowerCase();
            const usable = el => {
                if (!(el.tagName === 'BUTTON' || el.getAttribute('role') === 'button')) return false;
                if (isInsideChromeLandmark(el) || !visEl(el)) return false;
                if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
                return !/aspect-square/.test(String(el.className || ''));
            };
            const all = queryAllDeep(document).filter(usable);
            let best = all.find(el => WORDS.includes(label(el)));
            if (!best) best = all.find(el => /^confirm\b/.test(label(el)));
            if (!best) best = all.find(el => {
                const r = el.getBoundingClientRect();
                const t = label(el);
                return r.width >= 48 && String(el.className || '').includes('bg-red-600') && t.length > 0 && t.length <= 12;
            });
            if (!best) return null;
            best.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'instant'});
            const c = getCenterCoords(best);
            return c ? {x: c.x, y: c.y, txt: label(best)} : null;
        })()"""))
        if confirm:
            await self._cdp_click(page, confirm["x"], confirm["y"])
            await page.wait(0.8)
            return True
        return False

    async def _ai_field_has_date(self, page, year: int, month: int, day: int, allow_no_year: bool = False) -> bool:
        target_iso = f"{year:04d}-{month:02d}-{day:02d}"
        controls = await page.evaluate(f"""(() => {{
            {SHADOW_WALKER_JS}
            const out = [];
            for (const el of queryAllDeep(document)) {{
                if (isInsideChromeLandmark(el)) continue;
                const r = el.getBoundingClientRect();
                const s = window.getComputedStyle(el);
                if (r.width <= 0 || r.height <= 0 || s.visibility === 'hidden' || s.display === 'none') continue;
                const clsStr = String(el.className || '');
                const meta = (
                    String(el.id || '') + ' ' +
                    clsStr + ' ' +
                    String(el.getAttribute('aria-label') || '') + ' ' +
                    String(el.getAttribute('placeholder') || '') + ' ' +
                    String(el.name || '')
                ).toLowerCase();
                const rawVal = (el.value !== undefined && el.value !== null && String(el.value) !== '')
                    ? String(el.value)
                    : String(el.innerText || '');
                const txt = rawVal.trim();
                if (!txt || txt.length > 160) continue;
                const ariaSel = el.getAttribute('aria-selected') === 'true' || el.getAttribute('aria-pressed') === 'true';
                const looksLikeDepartField =
                    (el.tagName === 'BUTTON' && /^depart/i.test(txt)) ||
                    /depart|date|calendar|picker/i.test(meta) ||
                    ariaSel;
                if (looksLikeDepartField) {{
                    out.push({{
                        isDepartBtn: el.tagName === 'BUTTON' && /^depart/i.test(txt),
                        txt,
                        ariaLabel: String(el.getAttribute('aria-label') || ''),
                        dataDate: String(el.getAttribute('data-date') || el.getAttribute('data-value') || '')
                    }});
                }}
            }}
            return out.slice(0, 60);
        }})()""")

        for item in controls or []:
            for field in (
                item.get("dataDate", ""),
                item.get("ariaLabel", ""),
                item.get("txt", ""),
            ):
                if self._date_matches_target(field, year, month, day):
                    logger.debug(f"[Air India] Verified departure date {target_iso} from field text: {field!r}")
                    return True
        if allow_no_year:
            for item in controls or []:
                if not item.get("isDepartBtn"):
                    continue
                for field in (item.get("ariaLabel", ""), item.get("txt", "")):
                    if _matches_day_month(field, month, day):
                        logger.debug(f"[Air India] Verified departure date {target_iso} (day+month only) from: {field!r}")
                        return True
        return False

    async def _ai_read_panes(self, page):
        raw = await page.evaluate(_js_tpl(r"""(() => {
            __SHADOW__
            __COMMON__
            __AIPANES__
            return aiPanes().map(p => ({text: p.label, year: p.year, month: p.month,
                left: p.left, right: p.right, top: p.top, bottom: p.bottom}));
        })()"""))
        panes = []
        for p in raw or []:
            try:
                y, m = int(p["year"]), int(p["month"])
            except (KeyError, TypeError, ValueError):
                continue
            panes.append({
                "text": p.get("text", ""), "year": y, "month": m, "ordinal": y * 12 + m,
                "left": p.get("left"), "top": p.get("top"),
            })
        return panes

    async def _ai_find_day(self, page, year: int, month: int, day: int):
        return await page.evaluate(_js_tpl(r"""(() => {
            __SHADOW__
            __COMMON__
            __AIPANES__
            const Y = __YEAR__, M = __MONTH__, D = __DAY__;
            const wanted = [String(D), (D < 10 ? '0' + D : String(D))];
            for (const p of aiPanes()) {
                if (p.year !== Y || p.month !== M) continue;
                const btns = Array.from(p.grid.querySelectorAll('button')).filter(b => {
                    if (b.disabled || b.getAttribute('aria-disabled') === 'true') return false;
                    if (/cursor-not-allowed|pointer-events-none/.test(String(b.className || ''))) return false;
                    if (!visEl(b)) return false;
                    return wanted.includes(String(b.innerText || '').trim());
                });
                if (btns.length === 0) continue;
                const b = btns[0];
                b.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'instant'});
                const c = getCenterCoords(b);
                if (!c) continue;
                return {x: c.x, y: c.y, txt: String(b.innerText || '').trim(), monthLabel: p.label,
                        selected: /bg-red-600/.test(String(b.className || ''))};
            }
            return null;
        })()""", YEAR=year, MONTH=month, DAY=day))

    async def _ai_find_nav(self, page, direction: str):
        return await page.evaluate(_js_tpl(r"""(() => {
            __SHADOW__
            __COMMON__
            __AIPANES__
            const dir = __DIR__;
            const norm = d => String(d || '').replace(/[\s,]+/g, '');
            const PREV = 'M1519l-7-77-7';
            const NEXT = 'M95l77-77';
            const panes = aiPanes();
            const paneTop = panes.length ? Math.min(...panes.map(p => p.top)) : 0;
            const cands = [];
            for (const el of queryAllDeep(document)) {
                if (el.tagName !== 'BUTTON' || isInsideChromeLandmark(el) || !visEl(el)) continue;
                if (/aspect-square/.test(String(el.className || ''))) continue;
                const svg = el.querySelector('svg');
                if (!svg) continue;
                const r = el.getBoundingClientRect();
                if (r.width < 16 || r.width > 64 || r.height < 16 || r.height > 64) continue;
                const dis = !!el.disabled || el.getAttribute('aria-disabled') === 'true';
                const d = Array.from(svg.querySelectorAll('path')).map(p => norm(p.getAttribute('d'))).join('|');
                cands.push({el: el, d: d, r: r, parent: el.parentElement, dis: dis});
            }
            const want = dir === 'next' ? NEXT : PREV;
            let pick = cands.filter(c => c.d.includes(want));
            if (pick.length === 0) {
                const groups = new Map();
                for (const c of cands) {
                    const arr = groups.get(c.parent) || [];
                    arr.push(c);
                    groups.set(c.parent, arr);
                }
                let best = null, bestDist = 1e9;
                for (const arr of groups.values()) {
                    if (arr.length < 2) continue;
                    const dist = Math.abs(arr[0].r.top - paneTop);
                    if (dist < bestDist) { best = arr; bestDist = dist; }
                }
                if (best) {
                    best.sort((a, b) => a.r.left - b.r.left);
                    pick = [dir === 'next' ? best[best.length - 1] : best[0]];
                }
            }
            pick = pick.filter(c => !c.dis);
            if (pick.length === 0) return null;
            const el = pick[0].el;
            el.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'instant'});
            const c = getCenterCoords(el);
            return c ? {x: c.x, y: c.y} : null;
        })()""", DIR=direction))

    async def _ai_pick_date(self, page) -> bool:
        target_year = self.dt.year
        target_month = self.dt.month
        target_day = self.dt.day
        target_ordinal = target_year * 12 + target_month
        logger.info(
            f"[Air India] Date selection requested={self.iso_date} "
            f"(year={target_year}, month={target_month:02d}, day={target_day:02d})"
        )

        async def _open_calendar():
            dep_btn = await page.evaluate(f"""(() => {{
                {SHADOW_WALKER_JS}
                const btns = queryAllDeep(document).filter(el => {{
                    if (isInsideChromeLandmark(el)) return false;
                    if (el.tagName !== 'BUTTON') return false;
                    const r = el.getBoundingClientRect();
                    const s = window.getComputedStyle(el);
                    if (r.width < 30 || r.height < 18 || s.visibility === 'hidden' || s.display === 'none') return false;
                    return String(el.innerText || '').trim().toLowerCase().startsWith('depart');
                }});
                return btns.length > 0 ? getCenterCoords(btns[0]) : null;
            }})()""")
            if dep_btn:
                await self._cdp_click(page, dep_btn["x"], dep_btn["y"])
                await page.wait(1.0)

        panes = await self._ai_read_panes(page)
        if not panes:
            await _open_calendar()
            panes = await self._ai_read_panes(page)
            if not panes:
                await _open_calendar()

        max_steps = 36
        displayed_label = "none"

        for _ in range(max_steps + 1):
            panes = await self._ai_read_panes(page)
            displayed_label = ", ".join(p["text"] for p in panes) or "none"

            if not panes:
                logger.warning(
                    f"[Air India] Requested={self.iso_date} | DisplayedMonth=none | ClickedDay=none | "
                    f"FinalConfirmedDate=FAILED (no calendar month/year headers found)"
                )
                return False

            ordinals = [p["ordinal"] for p in panes]

            if target_ordinal in ordinals:
                cell = await self._ai_find_day(page, target_year, target_month, target_day)
                if not cell:
                    logger.warning(
                        f"[Air India] Requested={self.iso_date} | DisplayedMonth={displayed_label} | ClickedDay=none | "
                        f"FinalConfirmedDate=FAILED (enabled day button not found in {target_year}-{target_month:02d} pane)"
                    )
                    return False

                logger.info(
                    f"[Air India] Requested={self.iso_date} | DisplayedMonth={cell.get('monthLabel')} | "
                    f"ClickedDay={cell.get('txt')}"
                )
                await self._cdp_click(page, cell["x"], cell["y"])
                await page.wait(0.8)

                after = await self._ai_find_day(page, target_year, target_month, target_day)
                selected_ok = bool(after and after.get("selected"))

                await self._ai_confirm_date(page)
                await page.wait(0.5)

                verified = await self._ai_field_has_date(page, target_year, target_month, target_day)
                if not verified:
                    verified = await self._ai_field_has_date(
                        page, target_year, target_month, target_day, allow_no_year=True
                    )
                if verified:
                    logger.info(f"[Air India] FinalConfirmedDate={self.iso_date}")
                    return True
                if selected_ok:
                    logger.warning(
                        f"[Air India] Requested={self.iso_date} | field text did not echo the date, but the "
                        f"{cell.get('monthLabel')} day {cell.get('txt')} cell was highlighted as selected; accepting."
                    )
                    logger.info(f"[Air India] FinalConfirmedDate={self.iso_date}")
                    return True
                logger.warning(
                    f"[Air India] Requested={self.iso_date} | DisplayedMonth={cell.get('monthLabel')} | "
                    f"ClickedDay={cell.get('txt')} | FinalConfirmedDate=UNCONFIRMED"
                )
                return False

            nav_dir = "next" if target_ordinal > max(ordinals) else "prev"
            nav = await self._ai_find_nav(page, nav_dir)
            if not nav:
                logger.warning(
                    f"[Air India] Requested={self.iso_date} | DisplayedMonth={displayed_label} | ClickedDay=none | "
                    f"FinalConfirmedDate=FAILED (no '{nav_dir}' arrow button found)"
                )
                return False

            await self._cdp_click(page, nav["x"], nav["y"])

            advanced = False
            for _poll in range(4):
                await page.wait(0.5)
                after_ord = [p["ordinal"] for p in await self._ai_read_panes(page)]
                if after_ord and sorted(after_ord) != sorted(ordinals) and (
                    (nav_dir == "next" and max(after_ord) > max(ordinals))
                    or (nav_dir == "prev" and min(after_ord) < min(ordinals))
                ):
                    advanced = True
                    break

            if not advanced:
                logger.warning(
                    f"[Air India] Requested={self.iso_date} | DisplayedMonth={displayed_label} | ClickedDay=none | "
                    f"FinalConfirmedDate=FAILED (datesheet did not advance in '{nav_dir}' direction)"
                )
                return False
            await page.wait(0.3)

        logger.warning(
            f"[Air India] Requested={self.iso_date} | DisplayedMonth={displayed_label} | ClickedDay=none | "
            f"FinalConfirmedDate=FAILED (exceeded {max_steps} navigation steps)"
        )
        return False

    async def scrape_air_india(self, browser):
        logger.info("Starting Air India Direct...")
        page = await browser.get("https://www.airindia.com/en-in/book-flights/")
        await page.wait(6.0)
        await self._dismiss_banner(page)

        ow = await page.evaluate(f"""(() => {{
            {SHADOW_WALKER_JS}
            const lbl = queryAllDeep(document).find(el => {{
                if (isInsideChromeLandmark(el)) return false;
                const r = el.getBoundingClientRect();
                const s = window.getComputedStyle(el);
                if (r.width <= 0 || r.height <= 0 || s.visibility === 'hidden' || s.display === 'none') return false;
                return ['LABEL', 'SPAN', 'BUTTON'].includes(el.tagName) && String(el.innerText || '').trim().toLowerCase() === 'one way';
            }});
            return lbl ? getCenterCoords(lbl) : null;
        }})()""")
        if ow:
            await self._cdp_click(page, ow["x"], ow["y"])
            await page.wait(0.6)

        if not await self._ai_select_city(page, "FROM", self.origin):
            logger.error(f"[Air India] Origin {self.origin} was not selected. Stopping Air India search.")
            return []
        if not await self._ai_select_city(page, "TO", self.dest):
            logger.error(f"[Air India] Destination {self.dest} was not selected. Stopping Air India search.")
            return []

        date_picked = await self._ai_pick_date(page)
        logger.info(f"[Air India] Date picked: {date_picked}")
        if not date_picked:
            logger.error(
                f"[Air India] Failed to confirm requested travel date {self.iso_date}. Stopping Air India search."
            )
            return []

        btn = await page.evaluate(f"""(() => {{
            {SHADOW_WALKER_JS}
            const btns = queryAllDeep(document).filter(el => {{
                if (isInsideChromeLandmark(el)) return false;
                if (el.tagName !== 'BUTTON') return false;
                const r = el.getBoundingClientRect();
                const s = window.getComputedStyle(el);
                if (r.width < 40 || r.height < 20 || s.visibility === 'hidden' || s.display === 'none') return false;
                return String(el.innerText || '').trim().toUpperCase() === 'SEARCH';
            }});
            return btns.length > 0 ? getCenterCoords(btns[0]) : null;
        }})()""")
        tabs_before = len(browser.tabs)
        if btn:
            await self._cdp_click(page, btn["x"], btn["y"])
            await self._wait_for_results_after_click(
                browser, page, tabs_before,
                lambda p: self._extract_cards(p, "Air India Direct", "AI"), 18.0, "Air India Direct",
            )
        else:
            logger.warning("[Air India] SEARCH button not found; results may not load.")

        if len(browser.tabs) > tabs_before:
            page = browser.tabs[-1]
            await page.bring_to_front()

        rows = await self._collect_scrolling(
            page, lambda: self._extract_cards(page, "Air India Direct", "AI"), passes=4, step=600
        )
        logger.info(f"Air India Direct extracted {len(rows)} rows")
        return rows

    # ----------------- 2. AIR INDIA EXPRESS (DIRECT AVAILABILITY URL + FALLBACK) -----------------
    async def _aix_safe_select(self, page, selector: str, timeout: float = 2.0):
        try:
            return await page.select(selector, timeout=timeout)
        except asyncio.TimeoutError:
            return None

    async def _aix_dismiss_cookies(self, page) -> bool:
        try:
            clicked = await page.evaluate(
                r"""(() => {
                    const SAFE = ['accept all', 'accept all cookies', 'accept', 'accept cookies', 'allow all', 'allow all cookies', 'got it', 'i agree'];
                    const isVis = el => {
                        const r = el.getBoundingClientRect();
                        const s = window.getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const btns = Array.from(document.querySelectorAll('button, [role="button"], a'));
                    for (const el of btns) {
                        if (!isVis(el) || el.disabled) continue;
                        const txt = String(el.innerText || el.getAttribute('aria-label') || '')
                            .trim().toLowerCase().replace(/\s+/g, ' ');
                        if (SAFE.includes(txt)) {
                            el.scrollIntoView({ block: 'center', behavior: 'instant' });
                            el.click();
                            return true;
                        }
                    }
                    return false;
                })()"""
            )
            if clicked:
                await page.wait(0.25)
            return bool(clicked)
        except Exception as exc:
            logger.debug(f"[Air India Express] Cookie dismissal skipped: {exc}")
            return False

    _AIX_INDIAN_HUB_CITIES = {
        "DEL": "Delhi",
        "BOM": "Mumbai",
        "BLR": "Bengaluru",
        "HYD": "Hyderabad",
        "MAA": "Chennai",
        "CCU": "Kolkata",
        "COK": "Kochi",
        "GOI": "Goa",
        "GOX": "Goa",
        "PNQ": "Pune",
        "AMD": "Ahmedabad",
        "JAI": "Jaipur",
        "LKO": "Lucknow",
        "TRV": "Thiruvananthapuram",
        "CCJ": "Kozhikode",
        "CNN": "Kannur",
        "ATQ": "Amritsar",
        "IXC": "Chandigarh",
        "IXB": "Bagdogra",
        "GAU": "Guwahati",
        "BBI": "Bhubaneswar",
        "PAT": "Patna",
        "IXR": "Ranchi",
        "VNS": "Varanasi",
        "NAG": "Nagpur",
        "IDR": "Indore",
        "SXR": "Srinagar",
        "IXJ": "Jammu",
        "IXL": "Leh",
        "IXM": "Madurai",
        "TRZ": "Tiruchirappalli",
        "CJB": "Coimbatore",
        "IXE": "Mangaluru",
        "VTZ": "Visakhapatnam",
        "VGA": "Vijayawada",
        "RPR": "Raipur",
        "IXZ": "Port Blair",
    }

    async def _aix_wait_dropdown_match(self, page, code: str, city_name: str, max_wait: float = 1.5) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max_wait
        js_match = _js_tpl(
            r"""(() => {
                const codeUpper = __CODE__;
                const cityUpper = __CITY__;
                const tokRe = new RegExp('(^|[^A-Z0-9])' + codeUpper + '([^A-Z0-9]|$)');
                const cityRe = cityUpper
                    ? new RegExp('(^|[^A-Z])' + cityUpper.replace(/[.*+?^${}()|[\]\\]/g, '\\\\$&') + '([^A-Z]|$)')
                    : null;
                const selector = [
                    'button.list-group-item',
                    '[id^="list-item-"]',
                    '.arrival-dropdown-holder button',
                    '.arrival-dropdown-holder [role="button"]',
                    '.arrival-dropdown-holder li',
                    '[class*="dropdown"] button',
                    '[class*="dropdown"] li',
                    '[class*="list-group"] button',
                    '[role="option"]',
                ].join(', ');
                const candidates = Array.from(document.querySelectorAll(selector));
                const visible = candidates.filter(el => {
                    const r = el.getBoundingClientRect();
                    const s = window.getComputedStyle(el);
                    return r.width > 20 && r.height > 14 && s.visibility !== 'hidden' && s.display !== 'none';
                });
                const upText = el => String(el.innerText || el.textContent || '').toUpperCase().replace(/\s+/g, ' ').trim();
                const target =
                    visible.find(el => tokRe.test(upText(el)) && (!cityRe || cityRe.test(upText(el)))) ||
                    visible.find(el => tokRe.test(upText(el))) ||
                    (cityRe && visible.find(el => cityRe.test(upText(el)))) ||
                    visible.find(el => upText(el).includes(codeUpper));
                if (!target) return false;
                target.scrollIntoView({ block: 'center', behavior: 'instant' });
                target.click();
                return true;
            })()""",
            CODE=code,
            CITY=city_name.upper(),
        )
        while True:
            if await page.evaluate(js_match):
                return True
            if loop.time() >= deadline:
                return False
            await page.wait(0.2)

    async def _aix_select_airport(self, page, field_selector: str, iata_code: str) -> bool:
        code = iata_code.upper()
        city_name = self._AIX_INDIAN_HUB_CITIES.get(code, "")
        for attempt in range(3):
            use_city = attempt >= 1 and bool(city_name)
            query_term = city_name if use_city else code
            poll_cap = 1.6 if use_city else 1.2

            field = await self._aix_safe_select(page, field_selector, timeout=3.5 if attempt == 0 else 2.0)
            if not field:
                logger.warning(f"[Air India Express] Missing OD trigger {field_selector} (attempt {attempt + 1})")
                await page.wait(0.4)
                continue

            await field.click()
            await page.wait(0.3)

            if await self._aix_wait_dropdown_match(page, code, city_name, max_wait=0.35):
                await page.wait(0.25)
                return True

            search_input = await self._aix_safe_select(page, "input#basic-url-destination", timeout=1.2)
            if not search_input:
                search_input = await self._aix_safe_select(page, "input[type='search']", timeout=1.0)
            if not search_input:
                search_input = await self._aix_safe_select(page, "input[type='text']", timeout=1.0)

            if search_input:
                await page.evaluate(
                    r"""(() => {
                        const isVis = el => {
                            const r = el.getBoundingClientRect();
                            const s = window.getComputedStyle(el);
                            return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                        };
                        const all = Array.from(document.querySelectorAll('input#basic-url-destination, input[type="search"], input[type="text"]'));
                        const el = all.find(isVis) || document.querySelector('input#basic-url-destination') || document.querySelector("input[type='search']");
                        if (!el) return;
                        el.focus();
                        el.value = '';
                        el.dispatchEvent(new Event('input', { bubbles: true }));
                        el.dispatchEvent(new Event('change', { bubbles: true }));
                    })()"""
                )
                try:
                    await search_input.send_keys(query_term)
                except Exception:
                    await self._type_text(page, query_term)

            if await self._aix_wait_dropdown_match(page, code, city_name, max_wait=poll_cap):
                await page.wait(0.25)
                return True
            logger.warning(f"[Air India Express] No dropdown match for {query_term} (attempt {attempt + 1})")
        return False

    async def _aix_pick_date(self, page) -> bool:
        start_btn = await self._aix_safe_select(page, "#start-date-input-button", timeout=2.5)
        if start_btn:
            await start_btn.click()
            await page.wait(0.3)

        target_year = self.dt.year
        target_month = self.dt.month
        target_day = str(self.dt.day)

        for _step in range(18):
            res = await page.evaluate(
                _js_tpl(
                    r"""(() => {
                        __COMMON__
                        const targetYear = __YEAR__;
                        const targetMonth = __MONTH__;
                        const targetDay = __DAY__;
                        const container = document.querySelector('#new-date-selection-container-desktop') || document;

                        const headings = Array.from(container.querySelectorAll('*')).filter(el => {
                            if (!visEl(el)) return false;
                            const t = String(el.innerText || '').trim();
                            return t.length > 0 && t.length <= 40 && parseMonthYear(t) !== null;
                        });

                        let searchRoot = container;
                        let sawAnyMonth = false;
                        let sawTargetMonth = false;

                        if (headings.length > 0) {
                            sawAnyMonth = true;
                            for (const h of headings) {
                                const ym = parseMonthYear(h.innerText);
                                if (ym && ym.year === targetYear && ym.month === targetMonth) {
                                    sawTargetMonth = true;
                                    let pane = h.parentElement;
                                    while (pane && pane !== container && pane.querySelectorAll('button, td, div, span').length < 20) {
                                        pane = pane.parentElement;
                                    }
                                    searchRoot = pane || container;
                                    break;
                                }
                            }
                        }

                        if (!sawAnyMonth || sawTargetMonth) {
                            const els = Array.from(searchRoot.querySelectorAll('button, td, div, span'));
                            for (const el of els) {
                                const txt = (el.innerText || '').trim();
                                if (txt !== targetDay) continue;
                                const r = el.getBoundingClientRect();
                                const cls = (el.className || '').toString().toLowerCase();
                                const ariaDisabled = el.getAttribute('aria-disabled');
                                const disabled = el.disabled || ariaDisabled === 'true' || cls.includes('disabled') || cls.includes('past');
                                if (!disabled && r.width >= 18 && r.width <= 70 && r.height >= 18 && r.height <= 70 && r.top > 250) {
                                    el.click();
                                    return { status: 'clicked' };
                                }
                            }
                            if (sawTargetMonth) return { status: 'day_unavailable' };
                        }

                        const nextBtns = Array.from(container.querySelectorAll('button, [role="button"]')).filter(el => {
                            if (!visEl(el) || el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
                            const lbl = (
                                String(el.getAttribute('aria-label') || '') + ' ' +
                                String(el.title || '') + ' ' +
                                String(el.className || '') + ' ' +
                                String(el.innerText || '')
                            ).toLowerCase();
                            return /next|forward|chevron-right|arrow-right|>|›|»/.test(lbl);
                        });
                        if (nextBtns.length > 0) {
                            nextBtns[nextBtns.length - 1].click();
                            return { status: 'advanced' };
                        }
                        return { status: 'no_next' };
                    })()""",
                    YEAR=target_year,
                    MONTH=target_month,
                    DAY=target_day,
                )
            )
            status = (res or {}).get("status")
            if status == "clicked":
                await page.wait(0.25)
                return True
            if status == "advanced":
                await page.wait(0.3)
                continue
            break
        return False

    def _aix_direct_search_urls(self):
        return [
            (
                f"https://www.airindiaexpress.com/flight-availability"
                f"?origin={self.origin}&destination={self.dest}&departureDate={self.iso_date}"
                f"&tripType=O&adultCount=1&childCount=0&infantCount=0&currency=INR"
            ),
            (
                f"https://www.airindiaexpress.com/book-flight/flight-selection"
                f"?origin={self.origin}&destination={self.dest}&departureDate={self.iso_date}"
                f"&tripType=OW&adults=1&children=0&infants=0&currency=INR"
            ),
        ]

    async def _aix_extract_verified_results(self, page):
        await self._wait_until(
            page, self._row_probe(lambda: self._extract_cards(page, "Air India Express", "IX")),
            14.0, settle=1.5, label="Air India Express",
        )
        await self._aix_dismiss_cookies(page)
        await self._dismiss_banner(page)

        if not await self._verify_results_page(page, "Air India Express"):
            await self._log_page_diag(page, "Air India Express")
            return []
        rows = await self._collect_scrolling(
            page, lambda: self._extract_cards(page, "Air India Express", "IX"), passes=4, step=600
        )
        if not rows:
            await self._log_page_diag(page, "Air India Express")
        return rows

    async def _aix_is_rate_limited(self, page) -> bool:
        try:
            body_text = await page.evaluate(
                "(() => String((document.body && document.body.innerText) || '').toLowerCase())()"
            )
            return bool(
                re.search(
                    r"\b(?:too many requests|rate limit(?:ed|ing)?|access denied|temporarily blocked|request blocked|429)\b",
                    body_text or "",
                )
            )
        except Exception as exc:
            logger.debug(f"[Air India Express] Rate-limit check skipped: {exc}")
            return False

    async def scrape_air_india_express(self, browser):
        logger.info("Starting Air India Express...")
        avail_url = (
            "https://www.airindiaexpress.com/flight-availability?/"
            + f"{self.origin}/{self.dest}/{self.iso_date}/N/1/0/0/0/0/0/0/O/N/INR/ST"
        )
        page = await browser.get(avail_url)
        await page.wait(14.0)
        await self._dismiss_banner(page)
        await self._scroll_page(page, passes=4, step=600)
        rows = await self._extract_cards(page, "Air India Express", "IX")
        if rows:
            logger.info(f"Air India Express extracted {len(rows)} rows")
            return rows

        rate_limited = await self._aix_is_rate_limited(page)
        if rate_limited:
            logger.warning("[Air India Express] Rate limiting detected on direct availability URL; running fallback flow.")
        else:
            await self._log_page_diag(page, "Air India Express")
            logger.warning("[Air India Express] Primary availability URL returned 0 rows; running fallback flow.")

        page = await browser.get("https://www.airindiaexpress.com/home")
        await self._aix_safe_select(page, "#new-flight-search-origin-field-text", timeout=4.5)
        await self._aix_dismiss_cookies(page)

        one_way = await self._aix_safe_select(page, '[id="One Way"]', timeout=1.5)
        if one_way:
            await one_way.click()
            await page.wait(0.2)

        widget_ready = (
            await self._aix_select_airport(page, "#new-flight-search-origin-field-text", self.origin)
            and await self._aix_select_airport(page, "#new-flight-search-destination-field-text", self.dest)
            and await self._aix_pick_date(page)
        )
        if widget_ready:
            logger.info("[Air India Express] Fallback widget inputs set; clicking search.")
            search_btn = await self._aix_safe_select(page, ".new-search-flight-button-container", timeout=2.5)
            if search_btn:
                await search_btn.click()
                fallback_rows = await self._aix_extract_verified_results(page)
                if fallback_rows:
                    logger.info(f"Air India Express extracted {len(fallback_rows)} rows (via fallback widget)")
                    return fallback_rows

        for direct_url in self._aix_direct_search_urls():
            logger.info(f"[Air India Express] Fallback trying direct URL: {direct_url}")
            page = await browser.get(direct_url)
            fallback_rows = await self._aix_extract_verified_results(page)
            if fallback_rows:
                logger.info(f"Air India Express extracted {len(fallback_rows)} rows (via fallback direct URL)")
                return fallback_rows

        logger.info("Air India Express extracted 0 rows")
        return []

    # ----------------- 3. INDIGO (CAPTURED DOM LOGIC) -----------------

    async def _indigo_field_code(self, page, role: str):
        v = await page.evaluate(_js_tpl(r"""(() => {
            __SHADOW__
            __COMMON__
            __IGFIELD__
            return igValue(__ROLE__);
        })()""", ROLE=role.lower()))
        return str(v).upper() if v else None

    async def _indigo_select_city(self, page, code: str, role: str) -> bool:
        code = code.upper()
        role = role.lower()

        def _tpl(body: str):
            return _js_tpl(body, CODE=code, ROLE=role)

        for attempt in range(3):
            if await self._indigo_field_code(page, role) == code:
                logger.info(f"[IndiGo] {role} already = {code}")
                return True

            already_active = await page.evaluate(_tpl(r"""(() => {
                __SHADOW__
                __COMMON__
                __IGFIELD__
                const root = igRoot(__ROLE__);
                if (!root) return false;
                if (igRows(root).length > 0) return true;
                const inp = Array.from(root.querySelectorAll('input')).find(i =>
                    visEl(i) && !['hidden', 'checkbox', 'radio'].includes(i.type));
                return Boolean(inp && document.activeElement === inp);
            })()"""))
            if not already_active:
                trig = await page.evaluate(_tpl(r"""(() => {
                    __SHADOW__
                    __COMMON__
                    __IGFIELD__
                    const root = igRoot(__ROLE__);
                    if (!root) return null;
                    const f = root.querySelector('.booking-widget-field') || root;
                    f.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
                    return getCenterCoords(f);
                })()"""))
                if not trig:
                    logger.warning(f"[IndiGo] No trigger found for {role} ({code}) on attempt {attempt + 1}")
                    await page.wait(1.0)
                    continue
                await self._cdp_click(page, trig["x"], trig["y"])
                await page.wait(0.7)

            inp = await page.evaluate(_tpl(r"""(() => {
                __SHADOW__
                __COMMON__
                __IGFIELD__
                const root = igRoot(__ROLE__);
                if (!root) return null;
                const pop = root.querySelector('.bw-popover__content') || root;
                const cand = Array.from(pop.querySelectorAll('input')).concat(Array.from(root.querySelectorAll('input')))
                    .find(i => visEl(i) && !['hidden', 'checkbox', 'radio'].includes(i.type));
                if (!cand) return null;
                cand.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'instant'});
                return getCenterCoords(cand);
            })()"""))
            if inp:
                await self._cdp_click(page, inp["x"], inp["y"])
                await page.wait(0.25)
                await page.send(cdp_input.dispatch_key_event(type_="keyDown", key="Control", code="ControlLeft"))
                await page.send(cdp_input.dispatch_key_event(type_="keyDown", key="a", code="KeyA"))
                await page.send(cdp_input.dispatch_key_event(type_="keyUp", key="a", code="KeyA"))
                await page.send(cdp_input.dispatch_key_event(type_="keyUp", key="Control", code="ControlLeft"))
                await page.send(cdp_input.dispatch_key_event(type_="keyDown", key="Backspace", code="Backspace"))
                await page.send(cdp_input.dispatch_key_event(type_="keyUp", key="Backspace", code="Backspace"))
                await page.wait(0.15)
                await self._type_text(page, code)
                await page.wait(1.2)
            else:
                logger.warning(f"[IndiGo] No input found for {role}; trying list rows directly")

            opt = await page.evaluate(_tpl(r"""(() => {
                __SHADOW__
                __COMMON__
                __IGFIELD__
                const code = __CODE__;
                const root = igRoot(__ROLE__);
                if (!root) return null;
                const rows = igRows(root);
                let hit = rows.find(el => igRowCode(el) === code);
                if (!hit) {
                    const re = new RegExp('(^|[^A-Za-z0-9])' + code + '([^A-Za-z0-9]|$)', 'i');
                    hit = rows.find(el => re.test(String(el.innerText || '')));
                }
                if (!hit) return null;
                const target = hit.querySelector('.city-selection__list-item') || hit;
                target.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
                const c = getCenterCoords(target);
                return c ? {x: c.x, y: c.y, txt: String(target.innerText || '').trim().replace(/\n/g, ' ').slice(0, 70)} : null;
            })()"""))

            if opt:
                logger.info(f"[IndiGo] Clicking {role} option: {opt.get('txt')}")
                await self._cdp_click(page, opt["x"], opt["y"])
                await page.wait(0.8)
            else:
                logger.warning(f"[IndiGo] No list row for {code} in {role} popover (attempt {attempt + 1})")

            got = await self._indigo_field_code(page, role)
            if got == code:
                logger.info(f"[IndiGo] Selected {code} for {role} (attempt {attempt + 1})")
                return True
            logger.warning(f"[IndiGo] {role} shows {got!r}, expected {code} (attempt {attempt + 1})")

        logger.error(f"[IndiGo] Failed to select {code} for {role}")
        return False

    async def _indigo_read_month_headers(self, page):
        headers_raw = await page.evaluate(f"""(() => {{
            {SHADOW_WALKER_JS}
            const monthYearRe = /^(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\\s+\\d{{4}}$/i;
            return queryAllDeep(document)
                .filter(el => {{
                    if (isInsideChromeLandmark(el)) return false;
                    const r = el.getBoundingClientRect();
                    const s = window.getComputedStyle(el);
                    if (r.width <= 0 || r.height <= 0 || s.visibility === 'hidden' || s.display === 'none') return false;
                    const cls = String(el.className || '');
                    const t = String(el.innerText || '').trim().replace(/\\s+/g, ' ');
                    if (!t || t.length < 6 || t.length > 28 || !monthYearRe.test(t)) return false;
                    return cls.includes('rdrMonthName') || ['DIV', 'SPAN', 'P', 'H2', 'H3', 'H4'].includes(el.tagName);
                }})
                .map(el => {{
                    const r = el.getBoundingClientRect();
                    return {{
                        text: String(el.innerText || '').trim().replace(/\\s+/g, ' '),
                        left: Number(r.left) || 0,
                        right: Number(r.right) || 0,
                        top: Number(r.top) || 0,
                        bottom: Number(r.bottom) || 0
                    }};
                }});
        }})()""")

        parsed = []
        for h in headers_raw or []:
            ym = self._parse_month_year_text(h.get("text", ""))
            if ym:
                parsed.append({
                    "text": h.get("text", ""),
                    "year": ym[0],
                    "month": ym[1],
                    "ordinal": ym[0] * 12 + ym[1],
                    "left": float(h.get("left", 0.0)),
                    "right": float(h.get("right", 0.0)),
                    "top": float(h.get("top", 0.0)),
                    "bottom": float(h.get("bottom", 0.0)),
                })
        return parsed

    async def _indigo_verify_selected_date(self, page, year: int, month: int, day: int, allow_no_year: bool = False) -> bool:
        target_iso = f"{year:04d}-{month:02d}-{day:02d}"
        candidates = await page.evaluate(_js_tpl(r"""(() => {
            __SHADOW__
            __COMMON__
            const out = [];
            for (const el of queryAllDeep(document)) {
                if (isInsideChromeLandmark(el)) continue;
                const cls = String(el.className || '');
                const lbl = String(el.getAttribute('aria-label') || '');
                const dd = String(el.getAttribute('data-date') || '');
                const isField = cls.includes('booking-widget-field') ||
                                lbl.toLowerCase().startsWith('departuredate') ||
                                cls.includes('search-widget-form-body__departure');
                const isSelectedCell = !!dd && el.getAttribute('aria-selected') === 'true';
                if (!isField && !isSelectedCell) continue;
                if (isField && !visEl(el)) continue;
                const rawVal = (el.value !== undefined && el.value !== null && String(el.value) !== '')
                    ? String(el.value) : String(el.innerText || '');
                const val = rawVal.trim();
                if (isField && (!val || val.length > 220)) continue;
                out.push({val: val, ariaLabel: lbl, dataDate: dd, isSelectedCell: isSelectedCell, isField: isField});
            }
            return out.slice(0, 60);
        })()"""))

        for item in candidates or []:
            for field in (
                item.get("dataDate", "") if item.get("isSelectedCell") else "",
                item.get("ariaLabel", ""),
                item.get("val", ""),
            ):
                if field and self._date_matches_target(field, year, month, day):
                    logger.debug(f"[IndiGo] Verified selected date {target_iso} from field text: {field!r}")
                    return True
        if allow_no_year:
            for item in candidates or []:
                if not item.get("isField"):
                    continue
                for field in (item.get("ariaLabel", ""), item.get("val", "")):
                    if field and _matches_day_month(field, month, day):
                        logger.debug(f"[IndiGo] Verified selected date {target_iso} (day+month) from field text: {field!r}")
                        return True
        return False

    async def _indigo_find_day(self, page, year: int, month: int, day: int):
        iso = f"{year:04d}-{month:02d}-{day:02d}"
        month_long = datetime(year, month, day).strftime("%B")
        return await page.evaluate(_js_tpl(r"""(() => {
            __SHADOW__
            __COMMON__
            const ISO = __ISO__, Y = __YEAR__, M = __MONTH__, D = __DAY__, MONTH_LONG = __MONTHLONG__;
            const tail = (D + ' ' + MONTH_LONG + ' ' + Y).toLowerCase();
            const BAD = /rdrDayDisabled|rdrDayPassive/;
            const paneYM = btn => {
                const p = btn.closest('.rdrMonth');
                const n = p && p.querySelector('.rdrMonthName');
                return n ? parseMonthYear(n.innerText || n.textContent) : null;
            };
            const usable = btn => {
                if (!btn || btn.tagName !== 'BUTTON') return false;
                if (btn.disabled || btn.getAttribute('aria-disabled') === 'true') return false;
                if (BAD.test(String(btn.className || ''))) return false;
                if (!visEl(btn)) return false;
                const ym = paneYM(btn);
                if (ym && (ym.year !== Y || ym.month !== M)) return false;
                return true;
            };
            const els = queryAllDeep(document);
            let hit = null, how = '';
            for (const el of els) {
                if (!el.getAttribute || el.getAttribute('data-date') !== ISO) continue;
                const btn = el.closest('button');
                if (usable(btn)) { hit = btn; how = 'data-date'; break; }
            }
            if (!hit) {
                for (const el of els) {
                    if (!el.getAttribute) continue;
                    const lbl = String(el.getAttribute('aria-label') || '').toLowerCase().replace(/^selected\s+/, '').trim();
                    if (!lbl.endsWith(tail)) continue;
                    const before = lbl.length === tail.length ? ' ' : lbl[lbl.length - tail.length - 1];
                    if (!/[\s,]/.test(before)) continue;
                    const btn = el.closest('button');
                    if (usable(btn)) { hit = btn; how = 'aria-label'; break; }
                }
            }
            if (!hit) {
                for (const month of els.filter(e => e.classList && e.classList.contains('rdrMonth'))) {
                    const n = month.querySelector('.rdrMonthName');
                    const ym = n ? parseMonthYear(n.innerText || n.textContent) : null;
                    if (!ym || ym.year !== Y || ym.month !== M) continue;
                    const b = Array.from(month.querySelectorAll('button.rdrDay')).find(x =>
                        usable(x) && (String(x.innerText || '').trim().split(/\s+/)[0] === String(D)));
                    if (b) { hit = b; how = 'rdrMonth'; break; }
                }
            }
            if (!hit) return null;
            hit.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'instant'});
            const c = getCenterCoords(hit);
            const ym = paneYM(hit);
            return c ? {x: c.x, y: c.y, txt: String(D), how: how, monthLabel: ym ? ym.label : (MONTH_LONG + ' ' + Y)} : null;
        })()""", ISO=iso, YEAR=year, MONTH=month, DAY=day, MONTHLONG=month_long))

    async def _indigo_click_nav(self, page, direction: str):
        return await page.evaluate(_js_tpl(r"""(() => {
            __SHADOW__
            __COMMON__
            const dir = __DIR__;
            const wantLabel = dir === 'next' ? 'next month' : 'previous month';
            const wantCls = dir === 'next' ? ['rdrNextButton'] : ['rdrPprevButton', 'rdrPrevButton'];
            const btns = queryAllDeep(document).filter(el => {
                if (el.tagName !== 'BUTTON') return false;
                const cls = String(el.className || '');
                const lbl = String(el.getAttribute('aria-label') || '').trim().toLowerCase();
                if (!(lbl === wantLabel || wantCls.some(c => cls.includes(c)))) return false;
                if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
                const s = window.getComputedStyle(el);
                if (s.display === 'none' || s.visibility === 'hidden') return false;
                const wrap = el.closest('.rdrCalendarWrapper');
                if (!wrap) return false;
                const wr = wrap.getBoundingClientRect();
                return wr.width > 0 && wr.height > 0;
            });
            if (btns.length === 0) return null;
            const b = btns[0];
            const r = b.getBoundingClientRect();
            let clicked = false;
            try { b.click(); clicked = true; } catch (e) {}
            let fx = r.left + (dir === 'next' ? -11 : 15), fy = r.top + 23;
            const wrap = b.closest('.rdrCalendarWrapper');
            const head = wrap && wrap.querySelector('.rdrMonthAndYearWrapper');
            if (head) {
                const hr = head.getBoundingClientRect();
                if (hr.width > 0 && hr.height > 0) {
                    fx = dir === 'next' ? hr.right - 24 : hr.left + 24;
                    fy = hr.top + hr.height / 2;
                }
            }
            return {clicked: clicked, x: fx, y: fy};
        })()""", DIR=direction))

    async def _indigo_wait_advanced(self, page, before_ordinals, nav_dir: str) -> bool:
        for _ in range(4):
            await page.wait(0.5)
            after = [h["ordinal"] for h in await self._indigo_read_month_headers(page)]
            if after and sorted(after) != sorted(before_ordinals) and (
                (nav_dir == "next" and max(after) > max(before_ordinals))
                or (nav_dir == "prev" and min(after) < min(before_ordinals))
            ):
                return True
        return False

    async def _indigo_pick_date(self, page) -> bool:
        target_year = self.dt.year
        target_month = self.dt.month
        target_day = self.dt.day
        target_ordinal = target_year * 12 + target_month
        logger.info(
            f"[IndiGo] Date selection requested={self.iso_date} "
            f"(year={target_year}, month={target_month:02d}, day={target_day:02d})"
        )

        async def _open_calendar():
            dep = await page.evaluate(_js_tpl(r"""(() => {
                __SHADOW__
                __COMMON__
                const els = queryAllDeep(document).filter(el => {
                    if (isInsideChromeLandmark(el)) return false;
                    const r = el.getBoundingClientRect();
                    if (r.width < 24 || r.height < 16 || !visEl(el)) return false;
                    const cls = String(el.className || '');
                    const lbl = String(el.getAttribute('aria-label') || '').toLowerCase();
                    const t = String(el.innerText || '').trim().toLowerCase();
                    return lbl.startsWith('departuredate') || (cls.includes('booking-widget-field') && t.includes('departure'));
                });
                if (els.length === 0) return null;
                const best = els.find(el => String(el.getAttribute('aria-label') || '').toLowerCase().startsWith('departuredate')) || els[0];
                return getCenterCoords(best);
            })()"""))
            if dep:
                await self._cdp_click(page, dep["x"], dep["y"])
                await page.wait(1.0)

        if not await self._indigo_read_month_headers(page):
            await _open_calendar()
            if not await self._indigo_read_month_headers(page):
                await _open_calendar()

        max_steps = 36
        displayed_label = "none"

        for _ in range(max_steps + 1):
            parsed_headers = await self._indigo_read_month_headers(page)
            displayed_label = ", ".join(h["text"] for h in parsed_headers) or "none"

            if not parsed_headers:
                logger.warning(
                    f"[IndiGo] Requested={self.iso_date} | DisplayedMonth=none | ClickedDay=none | "
                    f"FinalConfirmedDate=FAILED (no calendar month/year headers found)"
                )
                return False

            ordinals = [h["ordinal"] for h in parsed_headers]

            if target_ordinal in ordinals:
                cell = await self._indigo_find_day(page, target_year, target_month, target_day)
                if not cell:
                    logger.warning(
                        f"[IndiGo] Requested={self.iso_date} | DisplayedMonth={displayed_label} | ClickedDay=none | "
                        f"FinalConfirmedDate=FAILED (enabled day cell not found; date may be disabled/outside booking window)"
                    )
                    return False

                logger.info(
                    f"[IndiGo] Requested={self.iso_date} | DisplayedMonth={cell.get('monthLabel')} | "
                    f"ClickedDay={cell.get('txt')}"
                )
                await self._cdp_click(page, cell["x"], cell["y"])
                await page.wait(0.8)
                confirmed = await self._indigo_verify_selected_date(page, target_year, target_month, target_day)
                if not confirmed:
                    confirmed = await self._indigo_verify_selected_date(
                        page, target_year, target_month, target_day, allow_no_year=True
                    )
                if confirmed:
                    logger.info(f"[IndiGo] FinalConfirmedDate={self.iso_date}")
                    return True
                logger.warning(
                    f"[IndiGo] Requested={self.iso_date} | DisplayedMonth={cell.get('monthLabel')} | "
                    f"ClickedDay={cell.get('txt')} | FinalConfirmedDate=UNCONFIRMED"
                )
                return False

            nav_dir = "next" if target_ordinal > max(ordinals) else "prev"
            nav = await self._indigo_click_nav(page, nav_dir)
            if not nav:
                logger.warning(
                    f"[IndiGo] Requested={self.iso_date} | DisplayedMonth={displayed_label} | ClickedDay=none | "
                    f"FinalConfirmedDate=FAILED (no enabled '{nav_dir}' rdr button)"
                )
                return False

            advanced = await self._indigo_wait_advanced(page, ordinals, nav_dir)
            if not advanced:
                await self._cdp_click(page, nav["x"], nav["y"])
                advanced = await self._indigo_wait_advanced(page, ordinals, nav_dir)

            if not advanced:
                logger.warning(
                    f"[IndiGo] Requested={self.iso_date} | DisplayedMonth={displayed_label} | ClickedDay=none | "
                    f"FinalConfirmedDate=FAILED (calendar did not advance on '{nav_dir}')"
                )
                return False
            await page.wait(0.3)

        logger.warning(
            f"[IndiGo] Requested={self.iso_date} | DisplayedMonth={displayed_label} | ClickedDay=none | "
            f"FinalConfirmedDate=FAILED (exceeded {max_steps} navigation steps)"
        )
        return False

    async def scrape_indigo(self, browser):
        logger.info("Starting IndiGo...")
        page = await browser.get("https://www.goindigo.in/")
        await page.wait(6.0)
        await self._dismiss_banner(page)

        if not await self._indigo_select_city(page, self.origin, "from"):
            logger.error(f"[IndiGo] Origin {self.origin} was not selected. Skipping IndiGo search.")
            return []
        if not await self._indigo_select_city(page, self.dest, "to"):
            logger.error(f"[IndiGo] Destination {self.dest} was not selected. Skipping IndiGo search.")
            return []

        date_picked = await self._indigo_pick_date(page)
        logger.info(f"[IndiGo] Date picked: {date_picked}")
        if not date_picked:
            logger.error(
                "[IndiGo] Requested travel date was not selected. "
                "Skipping search to avoid collecting fares for the wrong date."
            )
            return []

        tabs_before = len(browser.tabs)
        sbtn = await page.evaluate(f"""(() => {{
            {SHADOW_WALKER_JS}
            const cands = queryAllDeep(document).filter(el => {{
                if (isInsideChromeLandmark(el)) return false;
                if (!['BUTTON', 'A', 'DIV'].includes(el.tagName)) return false;
                const r = el.getBoundingClientRect();
                const s = window.getComputedStyle(el);
                if (r.width < 36 || r.height < 18 || r.top < 40 || r.top > 700 ||
                    s.visibility === 'hidden' || s.display === 'none') return false;
                const t = String(el.innerText || el.getAttribute('aria-label') || el.value || '').trim().toLowerCase();
                return t === 'search' || t === 'search flight' || t === 'search flights';
            }}).sort((a, b) => (a.tagName === 'BUTTON' ? 0 : 1) - (b.tagName === 'BUTTON' ? 0 : 1));
            return cands.length > 0 ? getCenterCoords(cands[0]) : null;
        }})()""")
        if sbtn:
            await self._cdp_click(page, sbtn["x"], sbtn["y"])
            await self._wait_for_results_after_click(
                browser, page, tabs_before,
                lambda p: self._extract_cards(p, "IndiGo", "6E"), 16.0, "IndiGo",
            )
        else:
            logger.warning("[IndiGo] Search button not found; results may not load.")

        if len(browser.tabs) > tabs_before:
            page = browser.tabs[-1]
            await page.bring_to_front()

        rows = await self._collect_scrolling(
            page, lambda: self._extract_cards(page, "IndiGo", "6E"), passes=4, step=600
        )
        if not rows:
            await self._log_page_diag(page, "IndiGo")
        logger.info(f"IndiGo extracted {len(rows)} rows")
        return rows

    # ----------------- 4. MAKEMYTRIP (DIAGNOSTICS + DEDICATED EXTRACTION) -----------------

    MMT_DATE_FORMATS = (
        "%d %b %y",
        "%a, %d %b %y",
        "%d %b %Y",
        "%a, %d %b %Y",
        "%d %B %y",
        "%a, %d %B %y",
        "%d %B %Y",
        "%a, %d %B %Y",
    )
    MMT_DATE_PATTERN = re.compile(
        r"\b(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s*)?\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(?:\d{4}|\d{2})\b",
        re.IGNORECASE,
    )

    def _mmt_verify_displayed_date(self, candidates) -> bool:
        if not candidates:
            return False

        for raw_item in candidates:
            if not isinstance(raw_item, str):
                continue
            cleaned = re.sub(r"\s+", " ", raw_item).strip()
            if not cleaned:
                continue

            matches = self.MMT_DATE_PATTERN.findall(cleaned)
            snippets = matches if matches else [cleaned]

            for snippet in snippets:
                norm_snippet = re.sub(
                    r"^([A-Za-z]{3}),\s*",
                    lambda m: f"{m.group(1).capitalize()}, ",
                    re.sub(r"\s+", " ", snippet).strip(),
                )
                for fmt in self.MMT_DATE_FORMATS:
                    try:
                        parsed_dt = datetime.strptime(norm_snippet, fmt)
                    except ValueError:
                        continue
                    if parsed_dt.strftime("%Y-%m-%d") == self.iso_date:
                        return True

        return False

    async def _mmt_collect_diagnostics(self, page) -> dict:
        origin_js = json.dumps(self.origin.upper())
        dest_js = json.dumps(self.dest.upper())

        diag = await page.evaluate(f"""(() => {{
            {SHADOW_WALKER_JS}
            const origin = {origin_js};
            const dest = {dest_js};

            const allEls = queryAllDeep(document);
            const shadowHosts = allEls.filter(el => Boolean(el.shadowRoot)).map(el => ({{
                tag: el.tagName,
                id: el.id || '',
                cls: String(el.className || '').slice(0, 60)
            }}));

            const bodyText = (document.body && document.body.innerText) ? String(document.body.innerText) : '';
            const lowerBody = bodyText.toLowerCase();

            const hasBlocked = /captcha|access denied|request blocked|unusual traffic|bot detected|verify you are human|forbidden/i.test(lowerBody);
            const hasLoading = /fetching flights|searching flights|loading flights|finding best fares|please wait/i.test(lowerBody);
            const hasEmpty = /no flights found|no flights available|try different dates|no matching flights|couldn't find any flights/i.test(lowerBody);

            const hasOrigin = new RegExp('\\\\b' + origin + '\\\\b').test(bodyText);
            const hasDest = new RegExp('\\\\b' + dest + '\\\\b').test(bodyText);

            const dateRe = /\\b(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\\s*)?\\d{{1,2}}\\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\\s+(?:\\d{{4}}|\\d{{2}})\\b/gi;
            const dateCandidates = [];
            for (const el of allEls) {{
                if (isInsideChromeLandmark(el)) continue;
                const r = el.getBoundingClientRect();
                const s = window.getComputedStyle(el);
                if (r.width <= 0 || r.height <= 0 || s.visibility === 'hidden' || s.display === 'none') continue;
                const txt = String(el.innerText || '').trim();
                if (!txt || txt.length > 120) continue;
                const found = txt.match(dateRe);
                if (found) {{
                    for (const f of found) dateCandidates.push(f);
                }}
            }}
            const bodyMatches = bodyText.match(dateRe);
            if (bodyMatches) {{
                for (const bm of bodyMatches.slice(0, 25)) dateCandidates.push(bm);
            }}

            const timeRe = /\\b(?:([01]?\\d|2[0-3]):[0-5]\\d|(1[0-2]|0?[1-9]):[0-5]\\d\\s*(?:AM|PM))\\b/i;
            const fareCurrRe = /(?:₹|INR\\s?)\\s?[1-9]\\d{{0,2}}(?:,\\d{{2,3}})+|(?:₹|INR\\s?)\\s?[1-9]\\d{{3,}}/i;
            const flightRe = /\\b(?:6E|AI|IX|QP|SG|UK|9I)\\s?-?\\s?\\d{{2,4}}\\b/i;

            const candidates = allEls.filter(el => {{
                if (isInsideChromeLandmark(el)) return false;
                const tag = el.tagName;
                if (!['DIV', 'LI', 'ARTICLE', 'SECTION', 'TR'].includes(tag)) return false;
                const r = el.getBoundingClientRect();
                const s = window.getComputedStyle(el);
                if (r.width < 220 || r.height < 45 || s.visibility === 'hidden' || s.display === 'none') return false;
                const txt = String(el.innerText || '').trim();
                if (!txt || txt.length > 6000) return false;
                return timeRe.test(txt) && (fareCurrRe.test(txt) || flightRe.test(txt));
            }});

            const samples = candidates.slice(0, 8).map(el => {{
                const r = el.getBoundingClientRect();
                const p = el.parentElement;
                const childTags = Array.from(el.children || []).slice(0, 8).map(c => c.tagName.toLowerCase());
                const nestedFare = Array.from(el.querySelectorAll('*')).some(c => {{
                    if (c === el) return false;
                    const ct = String(c.innerText || '').trim();
                    return ct.length < 120 && fareCurrRe.test(ct);
                }});
                const txt = String(el.innerText || '').trim();
                return {{
                    tag: el.tagName.toLowerCase(),
                    width: Math.round(r.width),
                    height: Math.round(r.height),
                    textLen: txt.length,
                    parentTag: p ? p.tagName.toLowerCase() : null,
                    childTags,
                    hasNestedFare: nestedFare,
                    hasCurrencyFare: fareCurrRe.test(txt),
                    hasFlightNo: flightRe.test(txt),
                    innerTextPreview: txt.replace(/\\s+/g, ' ').slice(0, 260)
                }};
            }});

            return {{
                url: window.location.href,
                title: document.title,
                hasOrigin,
                hasDest,
                dateCandidates: dateCandidates.slice(0, 30),
                hasBlocked,
                hasLoading,
                hasEmpty,
                scrollHeight: document.body ? document.body.scrollHeight : 0,
                shadowHostCount: shadowHosts.length,
                shadowHostsSample: shadowHosts.slice(0, 10),
                candidateCount: candidates.length,
                samples
            }};
        }})()""")
        result = diag or {}
        url_up = unquote(result.get("url") or "").upper()
        has_route = bool(result.get("hasOrigin") and result.get("hasDest")) or (
            self.origin in url_up and self.dest in url_up
        )
        has_date = self._date_in_url(result.get("url") or "") or self._mmt_verify_displayed_date(
            result.get("dateCandidates") or []
        )
        result["hasDate"] = has_date
        result["routeAndDateVerified"] = bool(has_route and has_date)
        return result

    async def _mmt_write_debug_snapshot(self, page, diag: dict):
        try:
            payload = {
                "route": f"{self.origin}->{self.dest}",
                "date": self.iso_date,
                "diagnostics": diag,
            }
            MMT_DIAG_JSON.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            html_str = await page.evaluate("(() => document.documentElement ? document.documentElement.outerHTML : '')()")
            if html_str:
                MMT_SNAPSHOT_HTML.write_text(html_str, encoding="utf-8")
            logger.info(f"[MakeMyTrip] Wrote diagnostic JSON -> {MMT_DIAG_JSON} and HTML snapshot -> {MMT_SNAPSHOT_HTML}")
        except Exception as exc:
            logger.warning(f"[MakeMyTrip] Failed writing debug snapshot: {exc}")

    async def _extract_mmt_cards(self, page, debug_rejections: bool = False):
        raw_cards = await page.evaluate(f"""(() => {{
            {SHADOW_WALKER_JS}
            const timeRe = /\\b(?:([01]?\\d|2[0-3]):[0-5]\\d|(1[0-2]|0?[1-9]):[0-5]\\d\\s*(?:AM|PM))\\b/i;
            const fareCurrRe = /(?:₹|INR\\s?)\\s?[1-9]\\d{{0,2}}(?:,\\d{{2,3}})+|(?:₹|INR\\s?)\\s?[1-9]\\d{{3,}}/i;
            const flightRe = /\\b(?:6E|AI|IX|QP|SG|UK|9I)\\s?-?\\s?\\d{{2,4}}\\b/i;

            const els = queryAllDeep(document).filter(el => {{
                if (isInsideChromeLandmark(el)) return false;
                const tag = el.tagName;
                if (!['DIV', 'LI', 'ARTICLE', 'SECTION', 'TR'].includes(tag)) return false;
                const r = el.getBoundingClientRect();
                const s = window.getComputedStyle(el);
                if (r.width < 220 || r.height < 45 || r.height > 2200 || s.visibility === 'hidden' || s.display === 'none') return false;
                const txt = String(el.innerText || '').trim();
                if (!txt || txt.length > 5000) return false;
                if (!timeRe.test(txt)) return false;
                return fareCurrRe.test(txt) || flightRe.test(txt);
            }});

            const pruned = els.filter(el => {{
                const r = el.getBoundingClientRect();
                const inner = Array.from(el.querySelectorAll('div, li, article, section, tr'));
                const hasCompleteChild = inner.some(c => {{
                    if (c === el) return false;
                    const cr = c.getBoundingClientRect();
                    if (!(cr.height >= 45 && cr.height < r.height - 20)) return false;  // cheap test first
                    const ct = String(c.innerText || '').trim();
                    return timeRe.test(ct) && fareCurrRe.test(ct);
                }});
                return !hasCompleteChild;
            }});

            const withFare = pruned.filter(el => fareCurrRe.test(String(el.innerText || '').trim()));
            const pool = withFare.length > 0 ? withFare : (pruned.length > 0 ? pruned : els);
            return pool.map(el => {{
                const r = el.getBoundingClientRect();
                return {{
                    text: String(el.innerText || '').trim(),
                    height: Math.round(r.height),
                    top: Math.round(r.top)
                }};
            }});
        }})()""")

        rows = []
        seen = set()
        for idx, item in enumerate(raw_cards or []):
            block = item.get("text", "") if isinstance(item, dict) else str(item)
            lines = [re.sub(r"\s+", " ", l).strip() for l in block.splitlines() if l.strip()]
            joined = " | ".join(lines)

            raw_times = [m.group(0) for m in RAW_TIME_RE.finditer(joined)]
            times = [_to_24h(t) for t in raw_times]
            if len(times) < 2:
                if debug_rejections:
                    logger.debug(f"[MakeMyTrip] Card #{idx} rejected: fewer than 2 timestamps ({times}) -> {joined[:120]}")
                continue

            fare = _pick_ticket_fare(joined)

            if fare is None:
                if debug_rejections:
                    logger.debug(f"[MakeMyTrip] Card #{idx} rejected: no valid INR fare >= {MIN_TICKET_FARE_INR} -> {joined[:120]}")
                continue

            flights = FLIGHT_NO_RE.findall(joined)
            row = {
                "Source": "MakeMyTrip",
                "Flight": flights[0].replace(" ", "").upper() if flights else "FLIGHT",
                "Route": f"{self.origin}->{self.dest}",
                "Date": self.iso_date,
                "Departure": times[0],
                "Arrival": times[1],
                "Fare_INR": fare,
                "Raw_Summary": joined[:180],
            }
            key = (row["Source"], row["Flight"], row["Departure"], row["Arrival"], row["Fare_INR"])
            if key not in seen:
                seen.add(key)
                rows.append(row)
            elif debug_rejections:
                logger.debug(f"[MakeMyTrip] Card #{idx} rejected: duplicate key {key} -> {joined[:120]}")

        rows.sort(key=lambda r: r["Fare_INR"])
        return rows

    async def _mmt_ready_probe(self, page) -> int:
        """Rows currently extractable, or 0 while the page still shows MMT's own 'loading flights' text."""
        rows = await self._extract_mmt_cards(page)
        if not rows:
            return 0
        loading = await page.evaluate(
            "(() => /fetching flights|searching flights|loading flights|finding best fares|please wait/i"
            ".test(String((document.body && document.body.innerText) || '')))()"
        )
        return 0 if loading else len(rows)

    async def scrape_mmt(self, browser):
        logger.info("Starting MakeMyTrip...")
        url = (
            "https://www.makemytrip.com/flight/search?itinerary="
            + f"{self.origin}-{self.dest}-{self.ddmmyyyy}&tripType=O&paxType=A-1_C-0_I-0&intl=false&cabinClass=E&lang=eng"
        )
        try:
            page = await browser.get(url)
            await self._wait_until(page, lambda: self._mmt_ready_probe(page), 14.0, settle=2.0, label="MakeMyTrip")
            await self._dismiss_banner(page)

            diag = await self._mmt_collect_diagnostics(page)
            logger.info(
                f"[MakeMyTrip] Route/Date verified={diag.get('routeAndDateVerified')} | "
                f"Blocked={diag.get('hasBlocked')} | Loading={diag.get('hasLoading')} | "
                f"Empty={diag.get('hasEmpty')} | ShadowHosts={diag.get('shadowHostCount')} | "
                f"Candidates={diag.get('candidateCount')}"
            )

            if diag.get("hasBlocked"):
                logger.warning("[MakeMyTrip] Access blocked or CAPTCHA detected on page; skipping extraction.")
                await self._mmt_write_debug_snapshot(page, diag)
                return []

            rows = []
            for attempt in range(2):
                rows = await self._collect_scrolling(
                    page, lambda: self._extract_mmt_cards(page), passes=6, step=700
                )
                diag = await self._mmt_collect_diagnostics(page)
                logger.info(
                    f"[MakeMyTrip] Pass {attempt + 1}: candidates={diag.get('candidateCount')}, valid_rows={len(rows)}"
                )
                if rows or diag.get("hasEmpty"):
                    break
                await page.wait(5.0)

            if rows and not diag.get("routeAndDateVerified"):
                logger.warning(
                    f"[MakeMyTrip] Route/date not confirmed on results page for {self.origin}->{self.dest} "
                    f"{self.iso_date}; discarding {len(rows)} rows to avoid wrong-date fares."
                )
                await self._mmt_write_debug_snapshot(page, diag)
                return []

            if not rows:
                await self._log_page_diag(page, "MakeMyTrip")
                await self._mmt_write_debug_snapshot(page, diag)
                if diag.get("hasEmpty"):
                    logger.info("[MakeMyTrip] Page indicates no flights available for the requested route/date.")
                elif diag.get("hasLoading"):
                    logger.warning("[MakeMyTrip] Page still appeared to be loading flight results after waits/scrolls.")
                elif (diag.get("candidateCount") or 0) > 0:
                    logger.warning(
                        "[MakeMyTrip] Candidate flight containers were present, but none passed time/fare validation. "
                        f"Check {MMT_DIAG_JSON} for sample structures."
                    )
                else:
                    logger.warning(
                        "[MakeMyTrip] Extraction failed: no flight result containers detected. "
                        f"Check {MMT_DIAG_JSON} and {MMT_SNAPSHOT_HTML}."
                    )

            logger.info(f"MakeMyTrip extracted {len(rows)} rows")
            return rows
        except Exception as exc:
            logger.error(f"MakeMyTrip failed: {exc}")
            return []

    # ----------------- 5. SKYSCANNER -----------------
    async def scrape_skyscanner(self, browser):
        logger.info("Starting Skyscanner...")
        url = (
            "https://www.skyscanner.co.in/transport/flights/"
            + f"{self.origin.lower()}/{self.dest.lower()}/{self.yymmdd}/?adultsv2=1&cabinclass=economy&rtn=0"
        )
        page = await browser.get(url)
        await self._wait_until(
            page, self._row_probe(lambda: self._extract_cards(page, "Skyscanner", "FLIGHT")),
            15.0, settle=3.0, label="Skyscanner",
        )
        await self._dismiss_banner(page)
        if not await self._verify_results_page(page, "Skyscanner"):
            await self._log_page_diag(page, "Skyscanner")
            return []

        rows = await self._collect_scrolling(
            page, lambda: self._extract_cards(page, "Skyscanner", "FLIGHT", capture_carriers=True),
            passes=5, step=700,
        )
        # A card seen once before its logo was readable and once after would otherwise appear twice
        # (once as "FLIGHT", once with the airline name): keep only the named one.
        named = {(r["Departure"], r["Arrival"], r["Fare_INR"]) for r in rows if r["Flight"] != "FLIGHT"}
        rows = [r for r in rows if r["Flight"] != "FLIGHT" or (r["Departure"], r["Arrival"], r["Fare_INR"]) not in named]
        unresolved = sum(1 for r in rows if r["Flight"] == "FLIGHT")
        if unresolved:
            logger.warning(
                f"[Skyscanner] airline name not found for {unresolved}/{len(rows)} cards; "
                f"see the 'airline not resolved' DEBUG lines in {LOG_FILE} for the card markup that was seen."
            )
        if not rows:
            await self._log_page_diag(page, "Skyscanner")
        logger.info(f"Skyscanner extracted {len(rows)} rows")
        return rows

    # Display name -> scraper method. Used by run_source() so worker agents can run one source each.
    SOURCE_METHODS = {
        "Air India Direct": "scrape_air_india",
        "Air India Express": "scrape_air_india_express",
        "IndiGo": "scrape_indigo",
        "MakeMyTrip": "scrape_mmt",
        "Skyscanner": "scrape_skyscanner",
    }

    async def run_source(self, name: str, headless: bool = False, window_index: int = 0):
        """
        Scrape ONE source in its own browser with its own profile directory, so several of these can run
        concurrently (Chrome cannot share one user-data-dir between live instances). Returns the rows
        sorted by fare; does not write the output JSON.
        """
        method = self.SOURCE_METHODS.get(name)
        if method is None:
            raise ValueError(f"Unknown source {name!r}; choose from {sorted(self.SOURCE_METHODS)}")
        slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        profile = PROFILE_DIR / slug
        profile.mkdir(parents=True, exist_ok=True)
        browser_args = ["--window-size=1366,768", *self.CHROME_BG_FLAGS]
        if window_index:
            browser_args.append(f"--window-position={40 * window_index},{30 * window_index}")
        browser = await zd.start(
            headless=headless,
            user_data_dir=str(profile),
            lang="en-IN",
            browser_args=browser_args,
        )
        scraper_coro = getattr(self, method)(browser)
        try:
            if name == "Air India Express":
                try:
                    rows = await asyncio.wait_for(scraper_coro, timeout=AIR_INDIA_EXPRESS_TIMEOUT_S)
                except asyncio.TimeoutError:
                    logger.warning(f"[Air India Express] Timed out after {AIR_INDIA_EXPRESS_TIMEOUT_S:.0f}s; returning partial/empty rows.")
                    rows = []
            else:
                rows = await scraper_coro
        finally:
            try:
                await browser.stop()
            except Exception as exc:
                logger.debug(f"[{name}] browser stop failed: {exc}")
        return sorted(rows or [], key=lambda r: r["Fare_INR"])

    async def _run_parallel(self, sources=None):
        """One browser (and profile dir) per source, all running at once; total time ~ the slowest source."""
        allowed = None if sources is None else {s.strip().lower() for s in sources}
        ordered = [n for n in self.PARALLEL_ORDER if n in self.SOURCE_METHODS]
        ordered += [n for n in self.SOURCE_METHODS if n not in ordered]   # any source added later still runs
        names = [n for n in ordered if allowed is None or n.lower() in allowed]
        PROFILE_DIR.mkdir(exist_ok=True)

        async def _one(idx: int, name: str):
            await asyncio.sleep(idx * self.PARALLEL_STAGGER_S)
            t0 = time.monotonic()
            try:
                rows = await self.run_source(name, window_index=idx)
            except Exception as exc:
                logger.error(f"{name} failed: {exc}")
                return []
            logger.info(f"[{name}] finished in {time.monotonic() - t0:.1f}s with {len(rows)} rows")
            return rows

        results = await asyncio.gather(*(_one(i, n) for i, n in enumerate(names)))
        return [row for rows in results for row in rows]

    async def run(self, sources=None, sequential: bool = False):
        started = time.monotonic()
        if sequential:
            all_rows = await self._run_sequential(sources)
        else:
            all_rows = await self._run_parallel(sources)
        all_rows.sort(key=lambda r: r["Fare_INR"])
        OUT_JSON.write_text(json.dumps(all_rows, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.info(
            f"Saved {len(all_rows)} total flight rows -> {OUT_JSON} in {time.monotonic() - started:.1f}s (log: {LOG_FILE})"
        )
        return all_rows

    async def _run_sequential(self, sources=None):
        """Original behaviour: one shared browser/profile, sources one after another (`--sequential`)."""
        PROFILE_DIR.mkdir(exist_ok=True)
        browser = await zd.start(
            headless=False,
            user_data_dir=str(PROFILE_DIR),
            lang="en-IN",
            browser_args=["--window-size=1366,768"],
        )
        all_rows = []
        scrapers = [
            ("Air India Direct", self.scrape_air_india),
            ("Air India Express", self.scrape_air_india_express),
            ("IndiGo", self.scrape_indigo),
            ("MakeMyTrip", self.scrape_mmt),
            ("Skyscanner", self.scrape_skyscanner),
        ]
        if sources is not None:
            allowed = {s.strip().lower() for s in sources}
            scrapers = [(name, fn) for name, fn in scrapers if name.lower() in allowed]
        try:
            for name, fn in scrapers:
                tabs_before = list(browser.tabs)
                try:
                    if name == "Air India Express":
                        try:
                            rows = await asyncio.wait_for(fn(browser), timeout=AIR_INDIA_EXPRESS_TIMEOUT_S)
                        except asyncio.TimeoutError:
                            logger.warning(f"[Air India Express] Timed out after {AIR_INDIA_EXPRESS_TIMEOUT_S:.0f}s; continuing.")
                            rows = []
                    else:
                        rows = await fn(browser)
                    all_rows.extend(rows)
                except Exception as exc:
                    logger.error(f"{name} failed: {exc}")
                finally:
                    for tab in list(browser.tabs):
                        if tab not in tabs_before:
                            try:
                                await tab.close()
                            except Exception as exc:
                                logger.debug(f"Could not close extra tab after {name}: {exc}")
        finally:
            await browser.stop()
        return all_rows


def _parse_cli(argv=None):
    parser = argparse.ArgumentParser(description="AeroIndex Zendriver Flight Fare Agent")
    parser.add_argument("--origin", required=True, help="3-letter origin airport IATA code (e.g., HYD)")
    parser.add_argument("--dest", required=True, help="3-letter destination airport IATA code (e.g., CCU)")
    parser.add_argument("--date", required=True, help="Travel date in YYYY-MM-DD format")
    parser.add_argument("--only-mmt", action="store_true", help="Run only the MakeMyTrip scraper")
    parser.add_argument("--sequential", action="store_true",
                        help="Run the sources one after another in a single browser (the original behaviour)")
    parser.add_argument("--fixed-waits", action="store_true",
                        help="Use the original fixed sleeps and smooth scrolling instead of adaptive waiting")
    args = parser.parse_args(argv)

    origin = args.origin.strip().upper()
    dest = args.dest.strip().upper()
    date_iso = args.date.strip()

    if not re.fullmatch(r"[A-Z]{3}", origin):
        parser.error(f"Invalid --origin '{args.origin}': must be a valid 3-letter airport code.")
    if not re.fullmatch(r"[A-Z]{3}", dest):
        parser.error(f"Invalid --dest '{args.dest}': must be a valid 3-letter airport code.")
    if origin == dest:
        parser.error(f"Invalid route: --origin and --dest cannot be identical ('{origin}').")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_iso):
        parser.error(f"Invalid --date '{args.date}': must strictly follow YYYY-MM-DD format.")
    try:
        datetime.strptime(date_iso, "%Y-%m-%d")
    except ValueError:
        parser.error(f"Invalid --date '{args.date}': not a valid calendar date.")

    return origin, dest, date_iso, args.only_mmt, args.sequential, args.fixed_waits


def _parse_args(argv=None):
    """Original 4-value signature, kept for any caller that imports it."""
    return _parse_cli(argv)[:4]


if __name__ == "__main__":
    origin_code, dest_code, travel_date, only_mmt, sequential_run, fixed_waits = _parse_cli()
    ADAPTIVE_WAITS = not fixed_waits
    agent = FlightFareAgent(origin=origin_code, dest=dest_code, date_iso=travel_date)
    asyncio.run(agent.run(sequential=sequential_run))