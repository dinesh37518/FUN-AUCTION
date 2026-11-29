# IPL Auction Arena — Phase 6.7 Production Readiness, Security, Performance & Deployment Audit

**Audit Date:** 2026-11-29  
**Repository:** `https://github.com/dinesh37518/FUN-AUCTION.git` (`main` @ `76a1a39`)  
**Scope:** Full Phases 1–6.6.1 technical & operational audit (read-only audit + isolated QA measurements; zero product/rule/scoring modifications performed)  
**Alembic Revision Verified:** `c7b2e19a4f10 (head)`

---

## 1. Executive Summary

IPL Auction Arena has a clean modular domain architecture (FastAPI + SQLAlchemy 2.x + PostgreSQL 16 + Redis 7 + Next.js 15 + `google-genai`), strong transactional consistency (`Room -> Lot -> FranchiseState` lock ordering, integer INR accounting, immutable purse ledger, transactional outbox), clean regression results (`62` backend tests, `19` frontend tests, lint, TypeScript, production build), and functioning live 10-franchise Gemini 3.1 Flash Lite integration.

However, empirical stage testing and code inspection identified **3 HIGH**, **6 MEDIUM**, **4 LOW**, and **1 INFO** findings that must be understood—with HIGH items resolved—before exposing the application to untrusted public traffic on staging/production. Chief among them: **Redis TCP socket hangs block synchronous HTTP auction endpoints indefinitely** (verified live via `docker pause ipl-auction-redis`), **Stage 2 Gemini loops hold PostgreSQL pooled connections open during external HTTPS calls**, and **production HTTP security hardening** (rate limiting, security response headers, CORS method/header restrictions, global rule-creation RBAC, WebSocket `Origin` checks, and error boundaries) is incomplete.

---

## 2. Architecture Audit (Stage A)

| ID | Status | Severity | Component | Finding Summary |
|---|---|---|---|---|
| `ARCH-01` | PASS | INFO | Backend & Frontend Layout | Clean separation across `api/v1`, `auth`, `db`, `ingestion`, `models`, `realtime`, `schemas`, `services`, `workers`, and Next.js modular components (`ArenaWorkspace`, `AuctionRoomPanel`, `SquadReportsPanel`, `AuctionAnalysisPanel`). |
| `ARCH-02` | WARNING | LOW | `backend/app/models/rule_profile.py` | Dead/duplicate SQLAlchemy `RuleProfile` class targeting `rule_profiles` coexists unused alongside canonical `backend/app/models/rules.py`; importing it would cause mapper conflict. |
| `ARCH-03` | PASS | INFO | Dependency & Build Hygiene | All runtime dependencies in `requirements.txt` and `frontend/package.json` match active imports (`google-genai>=1.0,<2.0`, `reportlab`, `PyJWT[crypto]`, `redis`, `lucide-react`); `pytest`/`httpx` are bundled in `requirements.txt` instead of separate `requirements-dev.txt`. |
| `ARCH-04` | WARNING | MEDIUM | `backend/app/main.py:20-47` | Background workers (`OutboxPublisherWorker`, `AuctionTimeoutWorker`, `AuctionAnalysisWorker`) run inside every ASGI web worker process; no standalone CLI worker entrypoint exists for separated horizontal web scaling. |

---

## 3. Security Findings (Stage B)

### Finding `SEC-01` — WebSocket Handshake Lacks `Origin` Header Allowlist Validation
- **Status:** FAIL
- **Severity:** **MEDIUM**
- **Affected Component:** [ws.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/api/v1/ws.py#L251-L286)
- **Evidence:** `simulation_room_websocket` validates JWT (`_extract_ws_credentials`) and room membership (`authorize_room_read`), but never inspects `websocket.headers.get("origin")` against `settings.cors_origins`. Browsers do not apply CORS preflights to `WebSocket` upgrades.
- **Risk:** Cross-Site WebSocket Hijacking (CSWSH) surface if future cookie-based auth is introduced or unexpected origins attempt socket handshakes with leaked subprotocol tokens.
- **Recommended Remediation:** Explicitly validate non-empty `Origin` against `settings.cors_origins` (allowing missing `Origin` only for non-browser CLI/health clients if intended, rejecting unauthorized browser origins with `4403`).
- **Approval Required:** Yes (security hardening change).

### Finding `SEC-02` — Unrestricted Global `POST /api/v1/rules` Creation by Any Authenticated User
- **Status:** WARNING
- **Severity:** **MEDIUM**
- **Affected Component:** [rules.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/api/v1/rules.py#L115-L147)
- **Evidence:** `create_rule_profile` checks `Depends(get_current_user)` only, allowing any regular authenticated user to insert shared `RuleProfile` rows with `is_simulation_preset=True` and `status="published"`.
- **Risk:** Pollutes global preset selector dropdowns visible to all users across rooms.
- **Recommended Remediation:** Restrict global `status="published"` preset creation to admin/staff claims or scope user-created custom rules cleanly via ownership metadata.
- **Approval Required:** Yes.

### Finding `SEC-03` — Missing HTTP API Rate Limiting & Strict HTTP Security Headers
- **Status:** FAIL
- **Severity:** **HIGH**
- **Affected Component:** [main.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/main.py#L56-L63), [next.config.ts](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/frontend/next.config.ts#L1-L7)
- **Evidence:**
  - Backend configures WebSocket per-connection rate limiting (`ws_rate_limit_messages=30/10s`), **zero** HTTP endpoint rate limiting (e.g., `/bids`, `/generate-lots`, `/reports/*.pdf`, `/analysis/retry` manual HTTP calls, or `/simulation-rooms` creation).
  - CORS specifies `allow_methods=["*"]`, `allow_headers=["*"]` with `allow_credentials=True`.
  - No `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, or production `Strict-Transport-Security` middleware/headers; OpenAPI `/docs` and `/redoc` remain exposed unconditionally in non-dev environments.
- **Risk:** HTTP endpoint abuse, CPU/PDF/DB exhaustion via unthrottled endpoints, and permissive CORS reflection/docs exposure in production.
- **Recommended Remediation:** Add Redis-backed per-IP/per-user HTTP rate limiting, explicit CORS method/header allowlists, security headers middleware, and disable `/docs`/`/redoc` when `ENVIRONMENT=production`.
- **Approval Required:** Yes.

### Additional Security Checks Audited
- **Authentication (`auth/security.py`):** **PASS** (fail-closed HTTP `503` outside `development` when verifier unconfigured; rejects `alg=none`; verifies signature, `exp`, `sub`, `aud`; restricts query-string `?token=` and `X-Dev-Actor-Id` strictly to `development`). Minor warning (`SEC-04`, **LOW**): line `126` leaks raw `PyJWTError` text (`detail=f"Invalid authentication token: {exc}"`), `_get_jwks_client` lacks explicit HTTP timeout, and `expected_issuer` becomes `None` if `SUPABASE_URL`/`SUPABASE_JWT_ISSUER` are omitted alongside `SUPABASE_JWT_SECRET`.
- **Authorization & Privacy:** **PASS** (verified live in Chrome E2E: unauthenticated `POST /simulation-rooms` -> `401`; cross-franchise bid -> `403`; cross-franchise `GET .../analysis/franchises/CSK` by MI -> `403`).
- **Secret Management:** **PASS** (verified `.gitignore` ignores `.env`, `.env.*`, `backend/.env`, `backups/`, `*.dump`, `dump.rdb`, `.venv/`; `git ls-files "*env*"` contains `.env.example` templates only; secret scan across all `139` committed files returned `0` hits; frontend source scan confirmed zero API keys and zero `localStorage`/`sessionStorage` token storage).

---

## 4. Database Integrity and Migration Safety (Stage C)

| ID | Status | Severity | Component | Finding Summary & Evidence |
|---|---|---|---|---|
| `DB-01` | PASS | INFO | Schema & Constraints (`ipl_auction`) | Verified Alembic head `c7b2e19a4f10`, 32 tables indexed (`auction_analysis_runs=8`, `auction_franchise_analyses=6`, `simulation_bids=8`, `franchise_purse_ledger=7`, `simulation_auction_lots=8`, etc.), canonical `Room -> Lot -> FranchiseState` `FOR UPDATE` locking order (`live_auction.py:1091`), and exact integer INR/Decimal accounting (`ledger_reconciled_after_sold=True` under 60-bid concurrent storm). |
| `DB-02` | PASS | INFO | Backup & Restore Drill | Custom dump [ipl_auction_pre_phase_6_7_20261129_105002.dump](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backups/pre_phase_6_7/ipl_auction_pre_phase_6_7_20261129_105002.dump) (`2,148,233` bytes, `307` TOC entries) restored cleanly into temporary `ipl_auction_restore_check` (`alembic=c7b2e19a4f10`, `players=1730`, `matches=1243`, `entries=1917`, `profiles=1`) and dropped afterward without altering `ipl_auction`. |
| `DB-03` | FAIL | **HIGH** | [auction_analysis.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/services/auction_analysis.py#L918-L1152), [analysis_worker.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/workers/analysis_worker.py#L46-L50) | **Long-Running DB Transaction / Pooled Connection Held During External Gemini HTTP Calls:** `AuctionAnalysisWorker.run_once` holds one pooled SQLAlchemy `Session` (and underlying PG connection) open across all 10 sequential synchronous Gemini API HTTP calls (35–80+ seconds per run). Multiple simultaneous analysis jobs or retries can exhaust `db_pool_size=5 + max_overflow=10 = 15`. |
| `DB-04` | WARNING | **MEDIUM** | [live_auction.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/api/v1/live_auction.py#L711-L714) | **N+1 Queries in Snapshot & Franchise Summary:** `_build_franchises_summary` executes per-franchise `reconcile_franchise_purse()` sequentially (`10x` round-trips per `/snapshot` & `/franchises/summary`), contributing to `441.5 ms` p50 / `757.0 ms` p95 read latency under 20 concurrent readers. |
| `DB-05` | WARNING | LOW | Alembic Test Downgrade (`5b0feba9b5b3`) | Pre-existing Phase 4 downgrade constraint restoration (`ck_franchise_purse_ledger_valid_ledger_entry_type`) fails if `AUCTION_PURSE_DEDUCTION` rows remain in the test database before `conftest.py` runs session `downgrade base`; safe on clean DBs, non-blocking to forward production upgrades. |

---

## 5. Redis and WebSocket Findings (Stage D)

| ID | Status | Severity | Component | Finding Summary & Evidence |
|---|---|---|---|---|
| `RD-01` | FAIL | **HIGH** | [manager.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/realtime/manager.py#L125,L415,L610), [publisher.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/realtime/publisher.py#L181-L191) | **Unbounded Synchronous Redis Socket Timeouts Cause HTTP Request Hangs:** Neither `redis.Redis.from_url` nor `redis.asyncio.from_url` sets `socket_timeout` or `socket_connect_timeout`. **Reproduced live (`docker pause ipl-auction-redis`):** `POST /bids` and `/snapshot` hung >5s (`TIMED_OUT_AFTER_5S_SOCKET_HANG`; earlier >20s `httpx.ReadTimeout`) because `publish_to_redis_sync` and `get_distributed_room_presence_sync` blocked on stalled Redis TCP sockets instead of failing fast to the PostgreSQL outbox fallback. |
| `RD-02` | PASS | INFO | Outbox Outage Recovery (`docker stop/start ipl-auction-redis`) | **Verified live when Redis returned immediate connection error:** `POST /bids` succeeded cleanly (`HTTP 201`), `GET /snapshot` returned `HTTP 200`, `simulation_event_outbox` queued `PENDING` row durably, and restarting Redis allowed `OutboxPublisherWorker` to drain `21/21` rows to `DELIVERED` while `/sync-status?since_sequence=19` deterministically replayed missed events `[20, 21]`. |
| `RD-03` | PASS | INFO | Race-Free WS Sync & Ordering | `ws.py` accepts & buffers sockets before snapshot query (`ROOM_SYNC` frame #1 -> flush `seq > snapshot_seq`), deduplicates via `sent_event_ids`, enforces `max_connections_per_room=100`, `max_connections_per_user=5`, `30 msgs / 10s` distributed WS rate limit, `<=15s` ACL revalidation, and `token_exp` close `4401`. |

---

## 6. Worker Reliability Findings (Stage D/H)

| ID | Status | Severity | Component | Finding Summary & Evidence |
|---|---|---|---|---|
| `WRK-01` | PASS | INFO | Concurrency Safety | All 3 workers use PostgreSQL `FOR UPDATE SKIP LOCKED` (`publisher.py:165`, `live_auction.py`, `auction_analysis.py:1183`); `AuctionAnalysisRun` adds partial unique index `uq_analysis_runs_single_inflight_room` + stale `PROCESSING` recovery (`180s`). Zero duplicate jobs or duplicate ledger debits occurred. |
| `WRK-02` | WARNING | **MEDIUM** | [publisher.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/realtime/publisher.py#L132) | **No Outbox Dead-Letter State:** Permanently undeliverable outbox rows stay `PENDING` forever (`attempts += 1`, capped backoff `30s`) rather than transitioning to `DEAD_LETTER`/`FAILED` after `max_attempts`, inflating table scans during prolonged Redis downtime. |

---

## 7. Gemini AI Reliability Findings (Stage E)

| ID | Status | Severity | Component | Finding Summary & Evidence |
|---|---|---|---|---|
| `AI-01` | PASS | INFO | [gemini_analysis.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/services/gemini_analysis.py#L17-L223) | Official `google-genai` SDK (`gemini-3.1-flash-lite`), `25s` timeout, `max_retries=2` exponential backoff on `408/429/500/502/503/504`, `<UNTRUSTED_AUCTION_DATA>` prompt isolation, strict `GeminiFranchiseAnalysisOutput` (`extra="forbid"`), zero secret leakage, and authoritative score isolation verified live on 10/10 franchises (`LIVEAI-30556`, automatically recovering from an attempt-1 `HTTP 504`). |
| `AI-02` | WARNING | **MEDIUM** | Quota & Throughput Controls | `Execute_analysis_run` processes 10 sequential Gemini calls (`~3–4s` each) per room without a shared token-bucket/semaphore across multiple concurrent completing rooms, and still calls Gemini for `0`-player empty squads (`8` calls wasted on 2-lot QA rooms), risking free-tier `429` exhaustion under concurrent room completions. |

---

## 8. Scoring-Quality Investigation Summary (Stage E)

Detailed analysis, empirical DB metadata distributions, reproducible examples (`97.92` vs `97.23` vs `83.65`), evaluation of all 7 fairness questions, and proposed backward-compatible `default_balanced_ipl_v2` improvements are documented in the companion report:
- **[PHASE_6_7_SCORING_QUALITY_RECOMMENDATIONS.md](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/docs/PHASE_6_7_SCORING_QUALITY_RECOMMENDATIONS.md)**

Key highlights (`WARNING`, **MEDIUM**, requires explicit approval before changing weights/logic):
- `921 / 1,730` (`53.24%`) DB players lack `PlayerSeason` / `PlayerSeasonStatistics` records (`batting_style` / `bowling_style` = `0/3,354`).
- An 18-player squad with `0%` verified stats drops only `0.69` pts (`97.23` vs `97.92`) due to the `0.70` neutral baseline (actually outscoring weak `0.45` verified players), whereas having `6/18` `unknown`-role players drops `-14.27` pts (`83.65`).
- Leaderboard rows only display `Stats Cov: %` by default rather than exposing `Role Cov %` alongside total score.

---

## 9. Frontend Findings (Stage F)

| ID | Status | Severity | Component | Finding Summary & Evidence |
|---|---|---|---|---|
| `FE-01` | PASS | INFO | Reliability & UX Tests | `19/19` frontend tests pass; Chrome E2E verified clean `401/403` handling, WS reconnect sequence resync, `?view=` URL Back/Forward history, disabled buttons while busy, idempotency keys on bids/lot-gen, and `0px` horizontal overflow across `360x800`, `768x1024`, `1366x768`, `1920x1080`. |
| `FE-02` | WARNING | **MEDIUM** | `frontend/app/` | **Missing React ErrorBoundary (`app/error.tsx`):** No Next.js segment error boundary catches unexpected client render exceptions cleanly with a localized retry fallback. |
| `FE-03` | WARNING | LOW | `frontend/app/` & Console | **`/favicon.ico` HTTP `404`:** Verified in headless Chrome CDP (`"404 http://localhost:3000/favicon.ico"` in `ctrlHttpErrors`); no `app/icon.svg` or `public/favicon.ico` present. |
| `FE-04` | WARNING | LOW | [AuctionRoomPanel.tsx](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/frontend/app/components/AuctionRoomPanel.tsx#L59-L60) | `WS_BASE = API_BASE.replace(/^http/, "ws")` assumes `NEXT_PUBLIC_API_URL` is configured properly with `https://` in production so WebSockets upgrade to `wss://`; an unset build falls back to `http://localhost:8000` (needs deployment env validation). Also note manual JWT paste UX is interim pending hosted Supabase Auth UI sign-in flow. |

---

## 10. Performance Measurements (Stage G)

Measured locally on **isolated `ipl_auction_qa`** (`1` FastAPI/uvicorn worker, PostgreSQL 16 Docker container with `pool_size=5, max_overflow=10`, Redis 7 Docker container, `GEMINI_API_KEY` cleared for pure platform load):

| Scenario | Sample / Concurrency | RPS | p50 | p95 | p99 | Max | Errors / Integrity |
|---|---|---:|---:|---:|---:|---:|---|
| Concurrent Bid Storm (3 LIVE rooms, 30 assigned actors) | `60` POST `/bids` (burst) | `47.31` | `897.34 ms` | `1199.47 ms` | `1234.47 ms` | `1253.45 ms` | `29` HTTP `201`, `31` HTTP `422` contention; `0` `5xx`; ledger reconciled `true` |
| Snapshot + Mode Pool Reads | `120` GET requests (`conc=20`) | `39.80` | `441.53 ms` | `756.98 ms` | `842.38 ms` | `842.44 ms` | `0` HTTP `5xx` |
| CSV & PDF Exports (Room 0) | `1` CSV + `1` PDF sequential | `N/A` | `251.83 ms` (CSV) / `300.09 ms` (PDF) | `—` | `—` | `—` | Valid `%PDF` & UTF-8 CSV |
| Live Gemini 3.1 Flash Lite (10 Franchises, Room `LIVEAI-30556`) | `10` sequential franchise analyses | `~0.12` | `~82 s` total end-to-end (incl. 1 `HTTP 504` retry) | `—` | `—` | `—` | `10/10` `COMPLETED`, `0` failed |
| Process Resource Telemetry (post-load) | FastAPI uvicorn worker (`PID 26340` parent / worker `6396`/`26340` runtime) | `—` | `—` | `—` | `—` | `—` | Max observed Python RSS `188.43 MB`, CPU `9.56 s`, `6` active PG conns |

- **Not Measured (`NOT TESTED`):** Multi-instance cross-node Pub/Sub throughput behind an external load balancer, >100 concurrent WS room stress on remote managed PG/Redis TLS links, and Vercel Edge CDN asset TTFB.
- **Primary Performance Bottlenecks Identified:**
  1. Coarse room-level `FOR UPDATE` row lock serializing concurrent bids + sync Redis publish in `place_bid` (`897 ms` p50).
  2. N+1 `reconcile_franchise_purse` calls inside `_build_franchises_summary` (`441 ms` p50 snapshot reads).
  3. Synchronous Redis `publish_to_redis_sync` with infinite timeout inside HTTP request handlers (`RD-01`).

---

## 11. Deployment Readiness (Stage H)

- **Target Mapping:**
  - **Frontend (`Vercel`):** Root `frontend`, build `npm run build`, start `npm run start`, `NEXT_PUBLIC_API_URL=https://<api-domain>` (ensures `wss://`), disable `poweredByHeader` (`PASS`), add security headers in `next.config.ts` (`PENDING`).
  - **Backend (`Render` or container):** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, `ENVIRONMENT=production`, `DEV_ALLOW_HEADER_AUTH=false`, managed PG (`DATABASE_URL` with SSL), managed Redis (`rediss://...`), `SUPABASE_URL` + `SUPABASE_JWT_AUDIENCE=authenticated` + `SUPABASE_JWT_ISSUER` (+ `SUPABASE_JWT_SECRET` or JWKS), `CORS_ORIGINS=["https://<frontend-domain>"]`, `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-3.1-flash-lite`.
  - **Workers:** Recommended to split `OutboxPublisherWorker`, `AuctionTimeoutWorker`, and `AuctionAnalysisWorker` into a dedicated background worker service (`ANALYSIS_WORKER_ENABLED=false` etc. on web tier when scaling web >1 instance), though `SKIP LOCKED` keeps single-instance startup safe immediately.
  - **Docker Readiness (`docker-compose.yml`):** Local infra compose only (`postgres:16` + `redis:7` with healthchecks & volumes). No production `Dockerfile` for backend/frontend exists yet (`WARNING`, `INFRA-01`).

---

## 12. Observability and Disaster Recovery (Stage I)

### Observability Gaps (`OBS-01`, **MEDIUM**, `WARNING`)
- Currently uses stdlib Python `logging` without JSON structured formatting, correlation/request IDs (`X-Request-ID`), Sentry/error-tracking integration, or Prometheus/OpenTelemetry metrics (`/metrics` absent).
- Gemini usage/latency telemetry is only debug/warning logged on failures — no persistent token usage / cost / latency counter table or structured metric exists.

### Recommended Operational Alerts
1. `GET /health` or `GET /api/v1/health/db` non-200 for `>= 2` consecutive 15s probes.
2. PostgreSQL connection pool utilization `>= 80%` or `pg_stat_activity` waiting on locks `> 5s`.
3. Redis ping failures / Pub/Sub reconnect errors `> 3/min`.
4. `simulation_event_outbox` `PENDING` rows older than `30s` or count `> 100`.
5. Worker heartbeat stall (`timeout_worker` / `outbox_worker` / `analysis_worker` inactive).
6. WebSocket `1011`/`4401` surge or disconnect spike `> 20%` of active sockets in 1m.
7. Gemini failure rate (`ai_status='FAILED'` / HTTP `429`/`5xx`) `> 20%` over 5m.
8. API HTTP `5xx` rate `> 1%` or `/bids` p95 latency `> 2000 ms`.

### Backup & Recovery Procedure
- **Policy Recommendation:** Daily automated `pg_dump -Fc` (or managed WAL PITR) before migrations/releases, `30-day` retention in encrypted off-host object storage, plus weekly automated test-restore checks into ephemeral DB (`pg_restore` + `SELECT version_num FROM alembic_version`).
- **Redis Recovery:** Redis stores ephemeral Pub/Sub, rate-limit windows, and TTL presence (`30s`); Postgres `simulation_room_events` + `simulation_event_outbox` + `/sync-status` remain authoritative across complete Redis flush/restart.

---

## 13. Regression Test & Live Baseline Results (Stage J)

Note: Full verification ran on the Phase 6.6.1 codebase commit `76a1a39`:
- **Backend (`pytest`):** **`62 passed, 0 failed`** (`.\.venv\Scripts\pytest.exe -q --tb=short` against clean `ipl_auction_test`, Alembic `c7b2e19a4f10 (head)`).
- **Frontend Tests (`npm test`):** **`19 passed, 0 failed`** (`auctionSync.test.mjs` + `squadReports.test.mjs`).
- **Frontend Lint (`npm run lint`):** **`PASS`** (`eslint .`, `0` errors).
- **Frontend TypeScript (`npx tsc --noEmit`):** **`PASS`** (`0` errors).
- **Frontend Production Build (`npm run build`):** **`PASS`** (`/` static chunk `40.8 kB`, First Load JS `144 kB`).
- **Database, Redis & Live Multiplayer/Gemini E2E:** Verified PostgreSQL 16 + Redis 7 healthy, `pg_restore` archive integrity verified, Redis stop/start outbox recovery verified, bounded load test verified (`0` `5xx`), and live Chrome CDP multiplayer + 10-franchise `gemini-3.1-flash-lite` E2E verified (`10/10` completed). Re-verify Git docs-only diff (`git status` & `git diff`) upon commit.

---

## 14–17. Prioritized Findings Register

### Critical Issues
- *None* (zero critical data-corruption, RCE, hardcoded committed secrets, or cross-tenant financial bypasses observed).

### High-Priority Issues (Must Fix Before Public Staging / Production)
1. **`RD-01` (FAIL / HIGH):** No `socket_timeout` / `socket_connect_timeout` on sync/async Redis clients (`backend/app/realtime/manager.py`); paused/blackholed Redis stalls block `/bids` & `/snapshot` HTTP calls indefinitely. *Approval required.*
2. **`DB-03` (FAIL / HIGH):** `AuctionAnalysisWorker` / `execute_analysis_run` holds pooled DB session open for 35–80+ seconds during external Gemini HTTP calls (`backend/app/services/auction_analysis.py`). *Approval required.*
3. **`SEC-03` (FAIL / HIGH):** Missing HTTP API rate limiting, permissive CORS `*` methods/headers, and missing HTTP security headers + production OpenAPI toggle (`backend/app/main.py`, `frontend/next.config.ts`). *Approval required.*

### Medium-Priority Issues
4. **`SEC-01` (FAIL / MEDIUM):** WebSocket endpoint lacks `Origin` header validation (`backend/app/api/v1/ws.py`). *Approval required.*
5. **`SEC-02` (WARNING / MEDIUM):** `POST /api/v1/rules` permits any authenticated user to publish global rule presets (`backend/app/api/v1/rules.py`). *Approval required.*
6. **`DB-04` (WARNING / MEDIUM):** N+1 `reconcile_franchise_purse()` calls in `_build_franchises_summary` slow `/snapshot` & `/franchises/summary` reads (`backend/app/api/v1/live_auction.py`). *Approval required.*
7. **`WRK-02` (WARNING / MEDIUM):** `simulation_event_outbox` lacks `max_attempts` / `DEAD_LETTER` state (`backend/app/realtime/publisher.py`). *Approval required.*
8. **`AI-02` (WARNING / MEDIUM):** Missing cross-room Gemini concurrency cap and empty-squad Gemini skip (`backend/app/services/auction_analysis.py`). *Approval required.*
9. **`ARCH-04` / `OBS-01` (WARNING / MEDIUM):** No standalone worker CLI entrypoint for multi-replica scaling; no structured JSON logging, request IDs, or Gemini cost telemetry. *Approval required.*
10. **`SCORE-01` (WARNING / MEDIUM):** Asymmetric missing-stats (`0.70`) vs `unknown`-role (`53.24%` DB players) scoring impact & missing leaderboard `Role Cov %` chip. *Approval required.*
11. **`FE-02` (WARNING / MEDIUM):** Missing Next.js `app/error.tsx` client error boundary (`frontend/app/`). *Approval required.*

### Low-Priority Issues
12. **`ARCH-02` (WARNING / LOW):** Unused duplicate `backend/app/models/rule_profile.py` file. *Approval required.*
13. **`SEC-04` (WARNING / LOW):** Raw `PyJWTError` string returned in HTTP `401` detail; `PyJWKClient` lacks explicit timeout; `iss` check optional if `SUPABASE_URL`/`SUPABASE_JWT_ISSUER` unset. *Approval required.*
14. **`DB-05` (WARNING / LOW):** Legacy Phase 4 downgrade constraint issue when test DB contains `AUCTION_PURSE_DEDUCTION` rows. *Approval required.*
15. **`FE-03` / `FE-04` (WARNING / LOW):** `/favicon.ico` returns HTTP `404`; interactive frontend still relies on manual JWT paste prior to hosted Supabase login integration. *Approval required.*

---

## 18. External Deployment Dependencies

Before staging/production deployment, the operator must provision:
1. **Supabase Auth Project:** Configure authentication providers, capture `SUPABASE_URL`, `SUPABASE_JWT_ISSUER`, `SUPABASE_JWT_AUDIENCE`, and `SUPABASE_JWT_SECRET`/JWKS URL, and integrate user login/session flow.
2. **Managed PostgreSQL 16:** Dedicated database with TLS, automated daily backups/PITR, and PgBouncer/connection limit >= sum of web + worker pools.
3. **Managed Redis 7:** TLS endpoint (`rediss://...`), password auth, and low-latency network adjacency to backend/workers.
4. **Hosting & Worker Runtime:** Frontend (`Vercel` or equivalent with HTTPS + custom domain), Backend + Worker (`Render` or container runtime running `uvicorn` + separate worker process).
5. **Gemini API Production Quota:** Funded Google AI / Gemini API key (`GEMINI_API_KEY`) with higher RPM/TPM quota than free tier if hosting concurrent 10-team auctions, rotated out of chat history before staging.

---

## 19. Recommended Remediation Plan (Pre-Staging Gate)

1. **P0 (Staging Blockers — Fast Fixes):**
   - Configure bounded `socket_timeout=2.0` and `socket_connect_timeout=1.5` on sync/async Redis clients (`RD-01`).
   - Refactor `execute_analysis_run` Stage 2 to release SQLAlchemy sessions between Gemini API calls (`DB-03`).
   - Add HTTP API rate-limit middleware/dependencies, explicit CORS allowlists, security headers, and `ENVIRONMENT=production` OpenAPI guard (`SEC-03`).
   - Add WebSocket `Origin` check (`SEC-01`) and `app/error.tsx` + `icon.svg`/`favicon.ico` (`FE-02`, `FE-03`).
2. **P1 (Scale & Governance Hardening):**
   - Aggregate `_build_franchises_summary` ledger sums into a single SQL `GROUP BY` query (`DB-04`).
   - Lock down global preset `RuleProfile` creation (`SEC-02`) and add outbox dead-letter threshold (`WRK-02`).
   - Add standalone worker CLI entrypoint, structured JSON logging, and request IDs (`ARCH-04`, `OBS-01`).
   - Approve & implement `default_balanced_ipl_v2` scoring calibration (`SCORE-01`, skipping Gemini on 0-player teams).

---

## 20. Final Readiness Verdict

### **READY FOR STAGING WITH CONDITIONS**

All core auction financial invariants, deterministic scoring, multiplayer WebSocket synchronization, 10-franchise `gemini-3.1-flash-lite` integration, and PostgreSQL backup/restore procedures pass cleanly (`62/62` backend tests, `19/19` frontend tests, live multiplayer & Gemini E2E pass). Public staging/production promotion is conditioned on approving and implementing the **3 HIGH** remediation items (`RD-01`, `DB-03`, `SEC-03`), WebSocket `Origin` enforcement (`SEC-01`), and provisioning external managed services (Supabase Auth, managed PostgreSQL/Redis, production hosting, and rotated Gemini quota).
