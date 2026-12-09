
"""FastAPI app: REST + SSE for the AeroIndex website.
Run: uvicorn app.main:app --port 8000
"""

import asyncio
import hmac
import logging
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .airports import load_airports, resolve_airport
from .analytics import Analytics
from .chat import ChatService, ChatUnavailable
from .config import IST, Settings, get_settings
from .db import create_pool
from .events import EventBus
from .orchestrator import Orchestrator
from .providers.api_fallback import build_fallback
from .providers.scraper import ScraperProvider
from .repo import Repo
from .scheduler import Scheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

MAX_WINDOW_DAYS = 360


def build_state(app: FastAPI, settings: Settings, pool, primary=None, fallback="auto"):
    repo = Repo(pool)
    bus = EventBus()

    if fallback == "auto":
        fallback = build_fallback(settings.fallback_provider, settings.demo_mode)

    orch = Orchestrator(
        repo,
        primary or ScraperProvider(settings),
        fallback,
        settings,
        bus,
    )

    analytics = Analytics(pool, repo, settings)

    app.state.settings = settings
    app.state.pool = pool
    app.state.repo = repo
    app.state.bus = bus
    app.state.orch = orch
    app.state.analytics = analytics
    app.state.chat = ChatService(analytics, orch, settings)
    app.state.scheduler = Scheduler(repo, orch, analytics, settings)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not getattr(app.state, "pool", None):
        settings = get_settings()
    pool = await create_pool(settings.database_url)
    build_state(app, settings, pool)

    airport_count = await load_airports(app.state.pool)
    logging.getLogger("api").info(
    "Loaded %s airports into lookup cache", airport_count
)

    if app.state.settings.scheduler_enabled:
        app.state.scheduler.start()

    yield

    await app.state.scheduler.stop()
    await app.state.pool.close()


app = FastAPI(
    title="AeroIndex API",
    version="1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)


# ---------------- helpers ----------------

def parse_route(
    origin: str,
    dest: str,
    date_str: Optional[str],
    default_days: int = 7,
):
    o, d = resolve_airport(origin), resolve_airport(dest)

    if not o or not d:
        raise HTTPException(400, "unknown airport; use a 3-letter IATA code")

    if o == d:
        raise HTTPException(400, "origin and destination must differ")

    today = datetime.now(IST).date()

    if date_str:
        try:
            travel = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(400, "date must be YYYY-MM-DD")
    else:
        travel = today + timedelta(days=default_days)

    if travel < today or travel > today + timedelta(days=MAX_WINDOW_DAYS):
        raise HTTPException(
            400,
            f"date must be between today and {MAX_WINDOW_DAYS} days ahead",
        )

    return o, d, travel


def require_admin(request: Request, x_admin_token: str = Header(default="")):
    token = request.app.state.settings.admin_token

    if not token:
        raise HTTPException(503, "admin endpoints disabled (ADMIN_TOKEN not set)")

    if not hmac.compare_digest(x_admin_token, token):
        raise HTTPException(401, "bad admin token")


# ---------------- models ----------------

class ChatMessage(BaseModel):
    role: str
    content: str = Field(max_length=2000)


class ChatRequest(BaseModel):
    messages: List[ChatMessage] = Field(min_length=1, max_length=40)


class RouteIn(BaseModel):
    origin: str
    dest: str
    days_ahead: List[int] = Field(default=[1, 7, 30], min_length=1, max_length=6)
    refresh_minutes: int = Field(default=60, ge=5, le=1440)


class FavoriteRouteIn(BaseModel):
    origin: str
    dest: str
    travel_date: date


# ---------------- public endpoints ----------------

@app.get("/api/health")
async def health(request: Request):
    s = request.app.state
    await s.pool.fetchval("SELECT 1")

    return {
        "ok": True,
        "pending_jobs": s.orch.pending,
        "sse_clients": s.bus.subscribers,
        "fallback": s.orch.fallback.name if s.orch.fallback else None,
        "demo_mode": s.settings.demo_mode,
    }


@app.get("/api/overview")
async def overview(request: Request):
    return {"routes": await request.app.state.analytics.overview()}


@app.get("/api/index")
async def index(request: Request, hours: int = Query(72, ge=1, le=2160)):
    return await request.app.state.analytics.index(hours)


@app.get("/api/fares")
async def fares(request: Request, origin: str, dest: str, date: Optional[str] = None):
    o, d, t = parse_route(origin, dest, date)
    out = await request.app.state.analytics.latest(o, d, t)
    out["refreshing"] = request.app.state.orch.is_running(o, d, t)
    return out


@app.get("/api/history")
async def history(
    request: Request,
    origin: str,
    dest: str,
    date: Optional[str] = None,
    hours: int = Query(24, ge=1, le=720),
):
    o, d, t = parse_route(origin, dest, date)
    return await request.app.state.analytics.intraday(o, d, t, hours)


@app.get("/api/analysis")
async def analysis(request: Request, origin: str, dest: str, date: Optional[str] = None):
    o, d, t = parse_route(origin, dest, date)
    return await request.app.state.analytics.analysis(o, d, t)


@app.post("/api/refresh")
async def refresh(request: Request, origin: str, dest: str, date: Optional[str] = None):
    """Queue a live refresh and return immediately; clients get the result over /api/stream."""
    s = request.app.state
    o, d, t = parse_route(origin, dest, date)

    if s.orch.is_running(o, d, t):
        return {"status": "already_running"}

    last = await s.repo.last_attempt_at(o, d, t)

    if last is not None:
        age = (datetime.now(last.tzinfo) - last).total_seconds()

        if age < s.settings.refresh_cooldown_seconds:
            return {
                "status": "cooldown",
                "retry_after_seconds": int(
                    s.settings.refresh_cooldown_seconds - age
                ),
            }

    if s.orch.pending >= s.settings.max_pending_jobs:
        raise HTTPException(429, "too many pending refreshes")

    task = asyncio.create_task(s.orch.run_job(o, d, t))
    task.add_done_callback(
        lambda tk: tk.exception()
        and logging.getLogger("api").error(
            "refresh failed: %s", tk.exception()
        )
    )

    return {"status": "queued"}


# ---------------- favorite routes ----------------

@app.get("/api/favorites")
async def list_favorites(request: Request):
    """Return all active favorite route/date pairs."""
    favorites = await request.app.state.repo.list_favorite_route_dates()
    return {"favorites": favorites}


@app.post("/api/favorites")
async def add_favorite(request: Request, body: FavoriteRouteIn):
    """Favorite a route/date pair already available in Live Fares."""
    s = request.app.state

    o, d, travel = parse_route(
        body.origin,
        body.dest,
        body.travel_date.isoformat(),
    )

    # Only allow route/date combinations that have appeared in Live Fares.
    exists = await s.pool.fetchval(
        """
        SELECT EXISTS (
            SELECT 1
            FROM scrape_runs r
            JOIN fare_observations f ON f.run_id = r.id
            WHERE r.origin = $1
              AND r.dest = $2
              AND r.travel_date = $3
              AND r.status IN ('ok', 'partial')
        )
        """,
        o,
        d,
        travel,
    )

    if not exists:
        raise HTTPException(
            404,
            "This route/date has no available fare observations in Live Fares",
        )

    favorite = await s.repo.favorite_route_date(o, d, travel)

    return {
        "ok": True,
        "favorite": favorite,
    }


@app.delete("/api/favorites")
async def remove_favorite(
    request: Request,
    origin: str,
    dest: str,
    travel_date: str,
):
    """Remove a specific route/date from favorites."""
    o, d, travel = parse_route(origin, dest, travel_date)

    removed = await request.app.state.repo.unfavorite_route_date(
        o,
        d,
        travel,
    )

    if not removed:
        raise HTTPException(404, "Favorite route/date not found")

    return {"ok": True}


@app.get("/api/stream")
async def stream(request: Request):
    bus: EventBus = request.app.state.bus
    q = bus.subscribe()

    async def gen():
        try:
            yield "event: hello\ndata: {}\n\n"

            while True:
                if await request.is_disconnected():
                    break

                try:
                    payload = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"event: update\ndata: {payload}\n\n"

                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"

        finally:
            bus.unsubscribe(q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/chat")
async def chat(request: Request, body: ChatRequest):
    try:
        return await request.app.state.chat.reply(
            [m.model_dump() for m in body.messages]
        )

    except ValueError as exc:
        raise HTTPException(400, str(exc))

    except ChatUnavailable as exc:
        raise HTTPException(503, f"chat unavailable: {exc}")


# ---------------- admin endpoints ----------------

@app.get("/api/routes")
async def list_routes(request: Request):
    return {"routes": await request.app.state.repo.list_routes()}


@app.post("/api/routes", dependencies=[Depends(require_admin)])
async def add_route(request: Request, body: RouteIn):
    o, d = resolve_airport(body.origin), resolve_airport(body.dest)

    if not o or not d or o == d:
        raise HTTPException(400, "invalid origin/destination")

    if any(x < 0 or x > MAX_WINDOW_DAYS for x in body.days_ahead):
        raise HTTPException(400, "days_ahead out of range")

    return await request.app.state.repo.upsert_route(
        o,
        d,
        sorted(set(body.days_ahead)),
        body.refresh_minutes,
    )


@app.delete("/api/routes/{origin}/{dest}", dependencies=[Depends(require_admin)])
async def remove_route(request: Request, origin: str, dest: str):
    o, d = resolve_airport(origin), resolve_airport(dest)

    if not o or d is None or not await request.app.state.repo.deactivate_route(o, d):
        raise HTTPException(404, "route not tracked")

    return {"ok": True}
