# AeroIndex – real-time Indian airfare index

FastAPI + Postgres backend, Next.js website, Ollama chatbot, browser-scraper worker agents with a pluggable API fallback.

```
                     ┌────────────── Scheduler (per tracked route/date) ─────────────┐
                     ▼                                                               │
  Scraper workers ─► Validator ─► (too few valid rows?) ─► Fallback API ─► Validator ─► Postgres
  (1 per airline)    sanity+outlier checks                  (your provider)             runs / fares / rejected
                                                                                           │
   Website ◄── REST + SSE (live push) ◄── FastAPI ◄── Analytics (intraday, trend, AeroIndex)
   Chat widget ──► Ollama (tool calling) ──► reads DB first; live refresh only if data missing/stale
```

## Run it

**1. Database** – `docker compose up -d` (or point `DATABASE_URL` at your own Postgres). Tables are created automatically on startup.

**2. Backend**
```bash
cd backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env     # then export the variables (or use your process manager); set ADMIN_TOKEN
uvicorn app.main:app --port 8000
```
**3. Track routes** (admin token required):
```bash
curl -X POST localhost:8000/api/routes -H 'X-Admin-Token: <ADMIN_TOKEN>' -H 'content-type: application/json' \
     -d '{"origin":"DEL","dest":"BOM","days_ahead":[1,7,30],"refresh_minutes":60}'
```
The scheduler then refreshes each (route, days-ahead) when its last good run is older than `refresh_minutes`
(failed attempts retry no sooner than `RETRY_MINUTES`).

**4. Website** – `cd frontend && npm install && cp .env.local.example .env.local && npm run dev` → http://localhost:3000

**5. Chatbot** – `ollama pull qwen2.5:7b` (any tool-calling model; set `OLLAMA_MODEL`). The model can only call
`get_latest_fares`, `get_fare_analysis`, `refresh_live_fares`, `get_airfare_index`; it is told never to quote a fare that did not come from a tool.

**Tests** – `cd backend && TEST_DATABASE_URL=postgresql://postgres@localhost:5432/airfare_test pytest` (needs an empty Postgres database; **the tests TRUNCATE its tables**, never point it at production).

## Components
| Piece | File | Notes |
|---|---|---|
| Scraper (zendriver) | `backend/scrapers/agent.py` | 5 sources, patched for the bugs found in review |
| Worker agents | `backend/scrapers/workers.py` | one browser+profile per source, parallel, per-worker timeout, failure isolation |
| Validator | `backend/app/validator.py` | structure, route/date match, fare bounds, duration, duplicates, outlier vs 72h median; rejects are stored |
| Orchestrator | `backend/app/orchestrator.py` | scrape → validate → fallback → persist → SSE; coalesces identical jobs; one scrape at a time |
| Fallback API | `backend/app/providers/api_fallback.py` | subclass `ApiFareProvider`, set `FALLBACK_PROVIDER=pkg.mod:Class` (template in the file) |
| Analytics | `backend/app/analytics.py` | intraday series, trend/volatility/range position, AeroIndex |
| API | `backend/app/main.py` | `/api/{overview,index,fares,history,analysis,refresh,stream,chat,routes,health}` |

**AeroIndex (Laspeyres).** Basket item = (route, days-ahead) series, priced at its cheapest validated fare. Per item, fixed after its first 24h:
`p0` = median cheapest fare, `q0` = median number of distinct flights per run (capacity proxy). Per hour:
`Index = 100 × Σ(p_t · q0) / Σ(p0 · q0)`. Quantities never change after the base period, so only price moves the index; 100 = base level.
A missed scrape carries the last price forward up to 6h so the basket stays constant; items without a base yet are excluded.
The weights are exposed in `/api/index` (`weights`) and shown on the dashboard. Replace `q0` with real passenger data by changing the
`n_flights` expression in `Analytics.index` if you obtain it. The index is relative to when you started collecting, so it needs a day or two of data.

## Things you must know
* **Scraping risk.** Airline/OTA sites forbid automated access in their terms and block bots. Expect CAPTCHAs, layout changes and breakage; the validator + fallback exist for this. For a public product, a licensed fares API as the primary source is the sustainable route. Keep refresh intervals polite.
* **Demo data.** `DEMO_MODE=true` + `FALLBACK_PROVIDER=demo` generate *synthetic* fares for development; they are stored with `provider='demo'`, hidden otherwise, and the UI badges them. Never enable in production.
* **Scraper on a server** needs a desktop Chrome (visible windows work best; headless is blocked more often) – on Linux use `xvfb-run`.
* **Not verified here:** live scraping of the real sites and a real Ollama model. Everything else (DB, pipeline, API, UI, SSE, chat tool loop with a fake model) was run end to end.
* Public endpoints are unauthenticated; `/api/refresh` has a cooldown, a pending-job cap, and de-duplication, but put a reverse proxy/rate limiter in front before exposing it.
