# Implementation Blueprint

## Product decisions
- **Two simulation modes (`auction_modes`)**:
  - **Vintage Mode**: `2008–2017` auction registrations, played with the 10 active simulation franchises.
  - **Fiery Mode**: `2018–2027` auction registrations (2027 provisional), played with the 10 active simulation franchises.
- **Historical vs. simulation separation**: Historical `season_franchises` preserve exact historical team participation and renames (`DD` vs `DC`, `KXIP` vs `PBKS`, `DCH` vs `SRH`, `KTK`, `PWI`, `RPS`, `GL`), while `auction_mode_franchises` binds both modes to the 10 active simulation franchises.
- Multiplayer auction rooms with 10 franchise slots, public/private rooms, optional AI slots, and an independent auction host (Phase 3+).
- Virtual currency displayed in INR Crores; no real-money wagering or cash-out.

## Architecture
Modular monolith:
- Next.js 15 + TypeScript frontend (`frontend/`) with live Vintage/Fiery mode explorer (`ModeExplorer`)
- FastAPI backend (`backend/`) with `/api/v1` endpoints for modes, seasons, franchises, players, auction history, and statistics
- PostgreSQL 16 as source of truth (SQLAlchemy 2.x + Alembic + Psycopg 3)
- Redis 7 for ephemeral coordination, not purse/accounting truth
- WebSockets for live auction events (Phase 5)
- Supabase Auth and Razorpay planned for later phases

## Development phases
1. Foundation and local development environment *(Complete)*
2. Historical database schema, migrations, ingestion framework, and 2008–2026 + provisional 2027 seed *(Complete)*
2.5. Historical archive import (Cricsheet ODC-By + MIT 2024 auction) and Vintage/Fiery two-mode configuration *(Complete)*
3. Versioned rules and retention engine *(Complete)*
4. Auction state machine and transactional bidding *(Complete)*
5. Multiplayer synchronization and reconnection
6. Squad builder and reports
7. Subscriptions and payment verification
8. Security, load testing and deployment

## Important safeguards
- Treat season rules as versioned data; keep IPL 2027 rules `provisional`/`UNVERIFIED` without inventing 2027 registrations or unverified historical retention prices.
- Use integer INR (`BigInteger`) or exact `Numeric` for money, never floating point.
- Keep canonical `Player` identity separate from `PlayerSeason` participation, `AuctionPlayerEntry` historical registration, and `RetentionChoice` simulation retentions.
- Record all simulation purse changes in the append-only `franchise_purse_ledger` enforced by a PostgreSQL `BEFORE UPDATE OR DELETE` immutability trigger.
- Record `DataSource` and `DataImportJob` provenance for every imported dataset.
