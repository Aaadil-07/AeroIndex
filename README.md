# AeroIndex – Real-Time Indian Airfare Price Index

**An autonomous, multi-agent airfare intelligence platform for tracking, analyzing, and comparing flight prices across India.**

AeroIndex is a full-stack airfare analytics platform that collects flight fare data from airline and online travel agency websites using browser automation, validates the collected information, and transforms it into meaningful airfare trends and a weighted market index.

It combines **Python, FastAPI, PostgreSQL, Next.js, autonomous browser-scraper workers, and a locally hosted LLM chatbot** to create a data-driven view of India's domestic airfare market.

---

## Overview

Airfare prices fluctuate constantly due to demand, availability, travel dates, and airline pricing strategies. Comparing individual flight prices does not always reveal the broader movement of the airfare market.

AeroIndex addresses this problem by continuously collecting fare observations across tracked routes and departure dates, validating the data, and calculating an aggregate airfare index.

The platform provides:

- Automated airfare collection from multiple airline and travel platforms.
- Parallel browser-based scraping through independent worker agents.
- Data validation, duplicate detection, and statistical outlier rejection.
- Pluggable API fallback when scraping returns insufficient valid results.
- PostgreSQL-based historical fare storage.
- A weighted Laspeyres-style airfare index.
- Intraday price movement, trends, volatility, and fare-range analytics.
- Live dashboard updates using Server-Sent Events (SSE).
- A local Ollama-powered chatbot with controlled database and analytics tool access.

## System Architecture

```text
                    ┌──────────────────────────────┐
                    │       Route Scheduler       │
                    │   (Route / Departure Date)   │
                    └──────────────┬───────────────┘
                                   │
                                   ▼
                    ┌──────────────────────────────┐
                    │       Scraper Workers       │
                    │                              │
                    │  IndiGo | Air India          │
                    │  Air India Express           │
                    │  MakeMyTrip | Skyscanner     │
                    └──────────────┬───────────────┘
                                   │
                                   ▼
                    ┌──────────────────────────────┐
                    │       Data Validator         │
                    │                              │
                    │  Structure / Route / Date    │
                    │  Fare Bounds / Duplicates    │
                    │  Duration / Outlier Checks   │
                    └──────────────┬───────────────┘
                                   │
                         Insufficient valid data?
                                   │
                         ┌─────────▼─────────┐
                         │   API Fallback    │
                         │   Fare Provider   │
                         └─────────┬─────────┘
                                   │
                                   ▼
                    ┌──────────────────────────────┐
                    │          PostgreSQL          │
                    │                              │
                    │ Runs | Fares | Rejections    │
                    │ Index Points | Routes        │
                    └──────────────┬───────────────┘
                                   │
                    ┌──────────────┴──────────────┐
                    │                             │
                    ▼                             ▼
          ┌──────────────────┐         ┌──────────────────┐
          │    Analytics     │         │   FastAPI Chat   │
          │                  │         │                  │
          │ Trends / Index   │         │  Ollama + Tools  │
          │ Volatility       │         │  + RAG           │
          └────────┬─────────┘         └────────┬─────────┘
                   │                            │
                   └──────────────┬─────────────┘
                                  ▼
                       ┌──────────────────┐
                       │   Next.js Web    │
                       │    Dashboard     │
                       │                  │
                       │ REST + Live SSE  │
                       │ Chat Interface   │
                       └──────────────────┘
```

## Core Components

| Component | Technology | Responsibility |
|---|---|---|
| Backend API | Python, FastAPI | REST APIs, business logic and orchestration |
| Database | PostgreSQL | Persistent fare, route and index storage |
| Frontend | Next.js, React, TypeScript | Interactive airfare dashboard |
| Browser automation | zendriver, Chrome | Automated fare collection |
| Worker agents | Python, asyncio | Parallel scraping and failure isolation |
| Scheduler | Python | Periodic route and date refresh |
| Validator | Python | Data quality and outlier checks |
| Fallback provider | Pluggable API integration | Alternative fare collection |
| LLM | Ollama, Qwen | Natural-language airfare assistant |
| RAG | Retrieval-based knowledge system | Contextual answers from project documentation |
| Live updates | Server-Sent Events | Real-time dashboard updates |

## Multi-Agent Scraping Architecture

AeroIndex uses a distributed-style worker architecture within its backend process.

Each scraping worker is responsible for an individual data source and operates with its own browser session and profile.

### 1. Scraper Agent

**File:** `backend/scrapers/agent.py`

The scraper agent uses `zendriver` to automate browser interactions with supported airline and travel websites.

Its responsibilities include:

- Opening and navigating fare-search pages.
- Entering origin, destination, and departure date.
- Extracting available flight and fare information.
- Normalizing collected records into a common structure.
- Handling browser and website failures.

### 2. Worker Agents

**File:** `backend/scrapers/workers.py`

Multiple workers execute independently and concurrently.

Each worker has:

- Its own browser and profile.
- A dedicated data source.
- Individual execution timeouts.
- Failure isolation.

This allows one source to fail without automatically stopping the remaining workers.

### 3. Validator

**File:** `backend/app/validator.py`

Raw scraped information is not directly trusted or stored as accepted fare data.

The validator checks:

- Required fields and data structure.
- Origin and destination consistency.
- Departure-date consistency.
- Fare boundaries.
- Flight duration.
- Duplicate observations.
- Statistical outliers against historical fare observations.

Rejected records are retained separately for debugging and data-quality analysis.

### 4. Orchestrator

**File:** `backend/app/orchestrator.py`

The orchestrator coordinates the scraping pipeline:

1. Receives a route and departure date.
2. Starts the scraper workers.
3. Collects worker results.
4. Sends observations through validation.
5. Checks whether enough valid records are available.
6. Invokes the fallback provider when necessary.
7. Validates fallback observations.
8. Persists accepted and rejected records.
9. Publishes updates through SSE.

It also coalesces identical pending jobs and controls concurrent scraping activity.

### 5. API Fallback

**File:** `backend/app/providers/api_fallback.py`

AeroIndex supports a pluggable API-based fare provider.

If browser scraping produces insufficient valid observations, the orchestrator can invoke the configured fallback provider.

This architecture separates data collection from the rest of the application and allows an API integration to be introduced without redesigning the entire pipeline.

## AeroIndex Calculation

AeroIndex uses a **Laspeyres-style weighted price index**.

Instead of simply averaging every collected flight fare, it uses a fixed basket of route and departure-date combinations.

### Basket construction

Each basket item represents a:

`(Route, Days-Ahead)` combination.

For example:

- DEL → BOM, 1 day ahead
- DEL → BOM, 7 days ahead
- DEL → BOM, 30 days ahead

The cheapest validated fare is used as the price for each basket item.

### Base-period values

After the initial 24-hour base period:

- `p0` = median cheapest fare for the basket item.
- `q0` = median number of distinct flights per run, used as a capacity proxy.

These base quantities remain fixed.

### Index formula

\[
\text{AeroIndex}_t =
100 \times
\frac{\sum_i p_{i,t}q_{i,0}}
{\sum_i p_{i,0}q_{i,0}}
\]

Where:

- \(p_{i,t}\): Current cheapest validated fare.
- \(p_{i,0}\): Base-period median cheapest fare.
- \(q_{i,0}\): Fixed base-period flight-count weight.
- \(i\): Individual basket item.

### Interpretation

| Index value | Interpretation |
|---|---|
| 100 | Base-period airfare level |
| Above 100 | Airfare levels have increased |
| Below 100 | Airfare levels have decreased |
| 110 | Approximately 10% above the base level |
| 90 | Approximately 10% below the base level |

If a scrape is missed, the last observed price can be carried forward for up to six hours to maintain basket continuity.

Items without an established base period are excluded.

**Important:** This is a relative index based on collected fare data, not an official government airfare index. The flight-count weight is a capacity proxy, not actual passenger-volume data.

## Analytics Engine

**File:** `backend/app/analytics.py`

The analytics module transforms stored fare observations into useful market information.

It supports:

- Intraday fare movement.
- Historical fare trends.
- Price volatility.
- Fare-range position.
- Aggregate AeroIndex calculations.
- Basket weights and index history.

This allows users to understand not just the cheapest available fare, but also how prices are moving over time.

## AI Chatbot and RAG

AeroIndex integrates a locally hosted LLM through Ollama.

The chatbot is designed to answer questions about available airfare information and AeroIndex functionality.

### LLM integration

The local model can interpret natural-language questions and select from a restricted set of backend tools.

Supported tools:

- `get_latest_fares`
- `get_fare_analysis`
- `refresh_live_fares`
- `get_airfare_index`

The LLM does not directly query PostgreSQL or browse airline websites.

Instead, it requests structured information through backend tools. This keeps fare retrieval and business logic under backend control.

The chatbot is instructed not to invent or quote fares that have not been returned by its tools.

### Retrieval-Augmented Generation (RAG)

AeroIndex also uses a retrieval-based knowledge system for questions about project functionality and documentation.

The general workflow is:

```text
User Question
      |
      ▼
Text Processing
      |
      ▼
Embedding Generation
      |
      ▼
Semantic Retrieval
      |
      ▼
Relevant Knowledge Chunks
      |
      ▼
LLM Context Construction
      |
      ▼
Grounded Response
```

Semantic retrieval helps identify relevant documentation based on meaning rather than relying exclusively on exact keyword matches.

RAG provides contextual information to the chatbot without requiring the entire knowledge base to be included in every prompt.

## Frontend and Live Updates

**Directory:** `frontend/`

The frontend is built with Next.js, React and TypeScript.

It communicates with the FastAPI backend through REST endpoints and Server-Sent Events.

Key functionality includes:

- Airfare overview and index display.
- Route-based fare comparisons.
- Historical fare information.
- Trend and volatility analysis.
- Live update handling.
- Integrated AI chatbot.

SSE allows the backend to push updates to connected dashboard clients without requiring continuous polling.

## API Endpoints

The backend exposes the following API groups:

| Endpoint | Purpose |
|---|---|
| `/api/health` | Backend health check |
| `/api/overview` | Dashboard overview |
| `/api/index` | AeroIndex and basket weights |
| `/api/fares` | Latest fare observations |
| `/api/history` | Historical fare data |
| `/api/analysis` | Fare analytics |
| `/api/refresh` | Trigger fare refresh |
| `/api/stream` | Server-Sent Events |
| `/api/chat` | AI chatbot |
| `/api/routes` | Manage tracked routes |

Refer to the backend implementation for the exact request parameters and response schemas.

## Technology Stack

**Backend**
- Python
- FastAPI
- PostgreSQL
- SQLAlchemy / database access layer
- asyncio

**Automation and data collection**
- zendriver
- Chrome browser automation
- Independent scraper workers
- Pluggable API provider

**Frontend**
- Next.js
- React
- TypeScript

**AI**
- Ollama
- Qwen2.5
- Tool calling
- Retrieval-Augmented Generation
- Semantic embeddings

**Infrastructure**
- Docker Compose
- PostgreSQL container
- REST APIs
- Server-Sent Events

---

## Installation and Local Setup

### Prerequisites

Install:

- Python 3.10 or compatible version required by the project.
- Node.js and npm.
- Docker Desktop.
- Google Chrome.
- Ollama.

### 1. Clone the repository

```bash
git clone https://github.com/Aaadil-07/AeroIndex.git
cd AeroIndex
```

### 2. Start PostgreSQL

```bash
docker compose up -d
```

Configure the database credentials in your environment.

The database service uses PostgreSQL 16 and exposes port `5433` on localhost by default.

### 3. Configure the backend

```powershell
cd backend

python -m venv .venv
.venv\Scripts\activate

pip install -r requirements.txt

Copy-Item .env.example .env
```

Configure the environment variables in `backend/.env`, including:

- `DATABASE_URL`
- `ADMIN_TOKEN`
- `OLLAMA_HOST`
- `OLLAMA_MODEL`
- Scraper configuration
- Fallback provider configuration

Use the actual variable names and defaults defined by the project configuration.

Start the backend:

```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

API documentation:

`http://127.0.0.1:8000/docs`

### 4. Configure Ollama

Pull the configured model:

```bash
ollama pull qwen2.5:3b
```

Ensure the Ollama service is running and that `OLLAMA_MODEL` matches the model installed locally.

### 5. Configure the frontend

Open another terminal:

```powershell
cd frontend

npm install

Copy-Item .env.local.example .env.local

npm run dev
```

Open:

`http://localhost:3000`

Configure the frontend API base URL in `.env.local` according to the project's frontend configuration.

### 6. Track an airfare route

Route creation requires the configured admin token.

Example:

```bash
curl -X POST http://localhost:8000/api/routes ^
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" ^
  -H "Content-Type: application/json" ^
  -d "{\"origin\":\"DEL\",\"dest\":\"BOM\",\"days_ahead\":[1,7,30],\"refresh_minutes\":60}"
```

The scheduler will periodically refresh the tracked route/date combinations according to their configured refresh interval.

---

## Testing

Run backend tests using an isolated test database:

```bash
cd backend

TEST_DATABASE_URL=postgresql://postgres@localhost:5432/airfare_test pytest
```

**Warning:** Tests may truncate database tables. Never point `TEST_DATABASE_URL` at your production database or a database containing important user data.

---

## Important Considerations

### Scraping limitations

Airline and online travel agency websites may restrict automated access through their terms of service, bot detection, CAPTCHAs and layout changes.

AeroIndex uses validation, failure isolation and an API fallback architecture to improve resilience.

For commercial or production deployment, a licensed airfare API is the recommended long-term data source.

### Production requirements

Before exposing AeroIndex publicly:

- Use a licensed and reliable airfare data provider.
- Configure production database credentials and secrets.
- Put authentication and rate limiting in front of sensitive endpoints.
- Secure administrative route-management operations.
- Configure HTTPS and CORS appropriately.
- Monitor scraper failures and database health.
- Configure persistent storage and backups.
- Never enable synthetic demo data in production.

### Current verification scope

The project has been developed with an end-to-end architecture covering database storage, backend APIs, orchestration, analytics, frontend integration and chatbot functionality.

Live scraping reliability against external airline websites and operation with a real Ollama model should be independently verified in the target deployment environment.

---

## Future Improvements

- Integration with licensed airfare APIs.
- Improved scraper resilience and source monitoring.
- More airline and travel-platform coverage.
- Passenger-volume-based index weighting.
- Route-specific price forecasting.
- Automated fare alerts.
- Historical market comparisons.
- Production deployment and monitoring.

---

## Project Information

**Project:** AeroIndex – Real-Time Indian Airfare Price Index

**Category:** Full-Stack Development | Data Engineering | AI/ML | Browser Automation

**Repository:** https://github.com/Aaadil-07/AeroIndex

**Core Objective:** Transform fragmented flight-price observations into a continuously updated, validated and analytically useful representation of the Indian airfare market.

---

*Built to make airfare movements measurable, comparable and understandable.*
