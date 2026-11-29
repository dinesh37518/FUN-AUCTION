# Phase 4 Checklist — Auction State Machine and Transactional Bidding

- [x] Room state machine (`DRAFT → WAITING → READY → LIVE ↔ PAUSED → COMPLETED`, terminal `CANCELLED`) with controller-only authorization and immutable `SimulationRoomEvent` audit logs.
- [x] Retention validation, purse reconciliation, retention lock, rule profile lock, and duplicate-free `SimulationAuctionLot` generation supporting historical mode pools (excluding retained players) and explicit custom simulation pools.
- [x] Configurable integer-INR bid increment tiers (`DEFAULT_SIMULATION_BID_INCREMENT_CONFIG`, rule profile override, or per-room `bid_increment_config`) with boundary validation.
- [x] Transactional bidding (`place_bid`) with canonical lock ordering (`Room -> Lot -> FranchiseState`), bidder authorization (`403`), server timer check, minimum increment, purse/squad/overseas validation, idempotency deduplication, and append-only `SimulationBid` trigger `trg_simulation_bids_immutable`.
- [x] Atomic `SOLD` / `UNSOLD` finalization & `AUCTION_PURCHASE` integration with `FranchisePurseLedger` + partial unique index `uq_ledger_single_auction_purchase_lot`.
- [x] Persisted server-authoritative countdown (`timer_deadline_at`, `paused_remaining_ms`), pause/resume, restart persistence, and `process_lot_timeout`.
- [x] Versioned REST APIs and minimal `AuctionRoomPanel` control/bidding console.
