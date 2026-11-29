# Phase 4.1 Checklist — Security & Financial Integrity Hardening

## 1. Authentication & Authorization (Supabase JWT + Fail-Closed Policy)
- [x] Verified Bearer JWT authentication (`app.auth.security`) supporting HS256 (`SUPABASE_JWT_SECRET`) and asymmetric RS256/ES256 (`SUPABASE_JWT_PUBLIC_KEY_PEM` or `SUPABASE_JWKS_URL` / `SUPABASE_URL`), rejecting `alg=none`, missing/expired/invalid `exp`/`sub`/`aud`/`iss` claims.
- [x] Fail-closed `503 Service Unavailable` outside `development` when no JWT verifier configuration is provided (`DEV_ALLOW_HEADER_AUTH` defaults to `false` and `X-Dev-Actor-Id` is never accepted outside `environment=development` with explicit opt-in).
- [x] Removed spoofable `X-Actor-Id` / `X-Actor-Role` trust across all rule, retention, room, lot, and bid mutation routes; actor identities derive solely from verified JWT `sub`.
- [x] Public API responses redact `controller_id`, `authorized_actor_id`, and `actor_id`.

## 2. Private Room Isolation & ACLs
- [x] Added `is_private` to `simulation_room_configs` and `simulation_room_memberships` (`participant` / `viewer` roles) in Alembic revision `e0d52e798f75`.
- [x] Enforced `authorize_room_read` across room list, room detail, lots, bids, franchise summary, ledger, events, and membership endpoints.

## 3. Rule Profile & Retention Slab Lock Integrity
- [x] Extended PostgreSQL triggers `trg_rule_profile_published_immutable` and `trg_retention_slab_published_immutable` with `FOR SHARE` row locking to block `RuleProfile` and child `RetentionSlab` mutations once any referencing room holds `rule_locked_at IS NOT NULL`, including `provisional` profiles.
- [x] Serialized room `READY` transition (`FOR UPDATE` on `RuleProfile`) against concurrent rule-profile updates.

## 4. Timeout Worker, Step Alignment, Recovery, Cancellation & Completion Policies
- [x] Managed DB-polling `AuctionTimeoutWorker` (`TIMEOUT_WORKER_ENABLED=true`, `TIMEOUT_WORKER_INTERVAL_SECONDS=2.0`) started cleanly inside FastAPI `lifespan` using PostgreSQL `FOR UPDATE SKIP LOCKED` and canonical `Room -> Lot -> FranchiseState` lock ordering (no Redis/WebSockets).
- [x] Bid step increment alignment enforced (`(bid_amount_inr - base_or_current) % active_step == 0`).
- [x] Controller lot recovery (`POST /lots/{lot_id}/recover`) supports explicit `REOPEN_PENDING` or `WITHDRAW` with mandatory audit reason while preserving historical `SimulationBid` rows and never marking winning bids `UNSOLD`.
- [x] Explicit `CANCELLED` (`settle_executed_withdraw_pending`) preserves already settled retentions and `SOLD` purchases while transitioning remaining `PENDING`/`OPEN`/`PAUSED` lots to `WITHDRAWN`.
- [x] Explicit `COMPLETED` validation (`strict_completion_checks=true`) blocks room completion while non-terminal lots remain or any franchise falls below `min_squad_size`.
- [x] Idempotent `generate-lots` (`SimulationLotGenerationReceipt` with `request_hash` conflict `409`), explicit lot base-price provenance (`historical_base_price_verified`, `provenance_label`), authoritative `SimulationFranchiseState.squad_size` / `overseas_count` eligibility checks, and hardened `AuctionRoomPanel` UI.
