# IPL Auction Arena — Phase 4

Multiplayer IPL auction simulation platform supporting **Vintage Mode (2008–2017)** and **Fiery Mode (2018–2027)**, versioned season rules, retention/RTM workflows, immutable purse ledgers, room state machine, and transactional bidding backed by PostgreSQL 16, SQLAlchemy 2.x, Alembic, FastAPI, and Next.js 15.

## Stack
- **Frontend:** Next.js 15, React 19, TypeScript, Tailwind CSS
- **Backend:** FastAPI, SQLAlchemy 2.x, Alembic, Psycopg 3, Pydantic Settings
- **Infrastructure:** PostgreSQL 16 and Redis 7 via Docker Compose

## Run locally (Windows PowerShell)

1. **Start infrastructure:**
   ```powershell
   docker compose up -d
   ```

2. **Configure environment files (never commit `.env`):**
   - Copy `backend/.env.example` to `backend/.env` and set `DATABASE_URL` and `TEST_DATABASE_URL`.
   - Copy `frontend/.env.example` to `frontend/.env.local` if customizing `NEXT_PUBLIC_API_URL`.

3. **Run database migrations and seed seasons, franchises, and modes:**
   ```powershell
   cd backend
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   alembic upgrade head
   python -m app.db.seed
   ```

4. **Optional: Import verified historical datasets:**
   ```powershell
   python -m app.ingestion.cricsheet <people.csv> <ipl_json_dir>
   python -m app.ingestion.auction_2024_mit <ipl_2024_auction.csv>
   python -m app.ingestion.wikipedia_auctions <wiki_cache_dir>
   python -m app.ingestion.completeness
   ```

5. **Start FastAPI backend:**
   ```powershell
   uvicorn app.main:app --reload --port 8000
   ```

6. **Run backend tests (uses separate `ipl_auction_test` database):**
   ```powershell
   cd backend
   .\.venv\Scripts\python.exe -m pytest -v
   ```

7. **Start Next.js frontend (Terminal 2):**
   ```powershell
   cd frontend
   npm install
   npm run dev
   ```

## Key API Endpoints
- Health: `GET /health`, `GET /api/v1/health/db`
- Modes & Completeness: `GET /api/v1/modes`, `GET /api/v1/modes/vintage`, `GET /api/v1/modes/fiery`, `GET /api/v1/modes/{mode_id}/franchises`, `GET /api/v1/modes/{mode_id}/players`, `GET /api/v1/modes/{mode_id}/players/filters`, `GET /api/v1/auction-completeness`
- Seasons & Franchises: `GET /api/v1/eras`, `GET /api/v1/seasons`, `GET /api/v1/seasons/{season_id}`, `GET /api/v1/franchises`, `GET /api/v1/seasons/{season_id}/franchises`, `GET /api/v1/rules/{season_id}`
- Rules, Retentions & Eligibility (Phase 3): `GET /api/v1/rules`, `POST /api/v1/rules`, `GET /api/v1/rules/profile/{rule_profile_id}`, `GET /api/v1/simulation-rooms`, `POST /api/v1/simulation-rooms`, `GET /api/v1/simulation-rooms/{room_id}`, `POST /api/v1/simulation-rooms/{room_id}/members`, `GET /api/v1/simulation-rooms/{room_id}/members`, `POST /api/v1/simulation-rooms/{room_id}/retentions`, `DELETE /api/v1/simulation-rooms/{room_id}/retentions/{retention_id}`, `GET /api/v1/simulation-rooms/{room_id}/franchises/{franchise_code}/ledger`, `POST /api/v1/simulation-rooms/{room_id}/validate-eligibility`
- Live Auction State Machine & Transactional Bidding (Phase 4 & 4.1): `POST /api/v1/simulation-rooms/{room_id}/lock-retentions`, `POST /api/v1/simulation-rooms/{room_id}/transition`, `POST /api/v1/simulation-rooms/{room_id}/generate-lots`, `GET /api/v1/simulation-rooms/{room_id}/lots`, `POST /api/v1/simulation-rooms/{room_id}/lots/open-next`, `POST /api/v1/simulation-rooms/{room_id}/lots/{lot_id}/open`, `POST /api/v1/simulation-rooms/{room_id}/lots/{lot_id}/bids`, `GET /api/v1/simulation-rooms/{room_id}/lots/{lot_id}/bids`, `POST /api/v1/simulation-rooms/{room_id}/lots/{lot_id}/finalize`, `POST /api/v1/simulation-rooms/{room_id}/lots/{lot_id}/recover`, `POST /api/v1/simulation-rooms/{room_id}/lots/{lot_id}/process-timeout`, `GET /api/v1/simulation-rooms/{room_id}/franchises/summary`, `GET /api/v1/simulation-rooms/{room_id}/events`
- Realtime Multiplayer, Snapshots & Presence (Phase 5): `WS /api/v1/ws/simulation-rooms/{room_id}`, `GET /api/v1/simulation-rooms/{room_id}/snapshot`
- Players & Auctions: `GET /api/v1/players`, `GET /api/v1/players/{player_id}`, `GET /api/v1/seasons/{season_id}/players`, `GET /api/v1/players/{player_id}/history`, `GET /api/v1/players/{player_id}/auction-history`, `GET /api/v1/players/{player_id}/statistics`, `GET /api/v1/seasons/{season_id}/auction-events`, `GET /api/v1/auction-events/{event_id}/players`

See [docs/MODE_CONFIGURATION.md](docs/MODE_CONFIGURATION.md), [docs/DATABASE_DESIGN.md](docs/DATABASE_DESIGN.md), [docs/HISTORICAL_DATA_GUIDE.md](docs/HISTORICAL_DATA_GUIDE.md), [docs/HISTORICAL_DATA_COMPLETENESS.md](docs/HISTORICAL_DATA_COMPLETENESS.md), [docs/PHASE_3_CHECKLIST.md](docs/PHASE_3_CHECKLIST.md), [docs/PHASE_4_CHECKLIST.md](docs/PHASE_4_CHECKLIST.md), [docs/PHASE_4_1_CHECKLIST.md](docs/PHASE_4_1_CHECKLIST.md), [docs/PHASE_5_CHECKLIST.md](docs/PHASE_5_CHECKLIST.md), and [docs/PHASE_5_1_CHECKLIST.md](docs/PHASE_5_1_CHECKLIST.md).
