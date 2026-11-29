# Database Design — IPL Auction Arena (Phase 2 through Phase 5.1)

All tables use UUID primary keys, explicit foreign keys, check constraints, unique constraints, indexes, and UTC timestamps (`created_at` / `updated_at` on mutable entities; `created_at` only on append-only financial/bid/event rows). Monetary amounts are stored strictly as 64-bit integer INR (`BigInteger`) — never floating point — and statistical averages/rates use exact `Numeric`.

## Implemented Tables (28 Tables across Revisions `9aabef7a558a` through `a4c8d12e90f3`)

1. **`eras`**: Groups seasons (`vintage`, `modern`).
2. **`seasons`**: Editions `ipl_2008` through `ipl_2026`, plus `ipl_2027_provisional`, with `status` and `data_status`.
3. **`franchises`**: Canonical master franchise records preserving distinct historical identities (`DD`, `DC`, `KXIP`, `PBKS`, `DCH`, `SRH`, `KTK`, `PWI`, `RPS`, `GL`, etc.).
4. **`season_franchises`**: Historical season-to-franchise participation (`UNIQUE(season_id, franchise_id)`, `UNIQUE(season_id, display_order)`).
5. **`auction_modes`**: Simulation mode definitions (`vintage` 2008–2017, `fiery` 2018–2027) with year range bounds and eligibility rules.
6. **`auction_mode_franchises`**: Maps each simulation mode to the 10 active simulation franchises (`UNIQUE(mode_id, franchise_id)`, `UNIQUE(mode_id, display_order)`).
7. **`players`**: Persistent canonical player identity (`primary_identity_reference` unique when present).
8. **`player_seasons`**: Season-scoped attributes and `season_team_id` (`UNIQUE(player_id, season_id)`).
9. **`auction_events`**: Mega/mini/inaugural auction events per season with optional `source_id` (`UNIQUE(season_id, event_name)`).
10. **`auction_player_entries`**: Player auction registrations (`SOLD`, `UNSOLD`, `WITHDRAWN`, `NOT_SOLD`, `UNKNOWN`), `transaction_type` (`auction_purchase`, `rtm_purchase`, `auction_unsold`, `auction_withdrawn`, `retained`, `traded`, `replacement_signing`, `other_movement`, `unknown` with DB check constraint blocking non-auction `SOLD` rows), integer `base_price_inr`/`final_price_inr`, preserved `original_currency`/`original_price_unit`/`original_base_price`/`original_final_price`, `winning_franchise_id`, `source_id`, and `source_status` (`UNIQUE(auction_event_id, player_id)`).
11. **`player_team_history`**: Season-level player-to-franchise associations (`auction_bought`, `retained`, `match_appearance`, etc.).
12. **`matches`**: Historical match records linked to `seasons` and participating franchises (`external_match_ref` unique).
13. **`player_match_statistics`**: Per-match batting, bowling, and fielding metrics (`UNIQUE(match_id, player_id)`).
14. **`player_season_statistics`**: Verified season aggregates stored separately from match rows (`UNIQUE(player_id, season_id)`).
15. **`rule_profiles`**: Versioned rules configuration (`UNIQUE(season_id, version)`), storing `mode_id`, `source_id`, `name`, `is_simulation_preset`, `purse_cap_inr`, `min_squad_size`, `max_squad_size`, `max_overseas_players`, `playing_xi_size`, `max_overseas_in_xi`, `max_retentions`, `max_capped_retentions`, `max_uncapped_retentions`, `max_overseas_retentions`, `max_rtm_cards`, `rtm_enabled`, `config_json`, `status`, and `source_status` with 11 DB check constraints.
16. **`data_sources`**: Publisher, URL, licensing, access date, and reliability status.
17. **`data_import_jobs`**: Execution audit log linking each dataset import to its `DataSource` and `error_summary`.
18. **`retention_slabs`**: Per-slot and category retention price deductions linked to `rule_profiles` (`UNIQUE(rule_profile_id, slot_order, player_category)`).
19. **`simulation_room_configs`**: Auction room configuration binding an `AuctionMode` and `RuleProfile` (`room_code` unique, `status` in `DRAFT`, `WAITING`, `READY`, `RETENTION_LOCKED`, `LIVE`, `PAUSED`, `COMPLETED`, `CANCELLED`), visibility (`is_private`), lifecycle policy flags (`strict_completion_checks`, `cancellation_policy`), atomic monotonic `last_event_sequence`, and `rule_locked_at` / `retentions_locked_at` audit timestamps.
20. **`simulation_franchise_states`**: Per-franchise pre-auction purse, retention count, squad size, overseas count, and RTM card counter within a room (`UNIQUE(room_config_id, franchise_id)`).
21. **`retention_choices`**: Simulation retention assignments (`UNIQUE(room_config_id, player_id)`, `UNIQUE(franchise_state_id, slot_order)`) kept strictly separate from historical `auction_player_entries`.
22. **`franchise_purse_ledger`**: Append-only immutable purse ledger (`entry_type` in `INITIAL_PURSE_CREDIT`, `RETENTION_DEDUCTION`, `RETENTION_RELEASE_REFUND`, `ADJUSTMENT`, `AUCTION_PURCHASE`; non-null unique `idempotency_key`; single initial credit index `uq_ledger_single_initial_credit`; single purchase per lot index `uq_ledger_single_auction_purchase_lot`) protected by PostgreSQL row-level trigger `trg_franchise_purse_ledger_immutable`.
23. **`simulation_room_events`**: Immutable state machine and auction audit log (`sequence_number` unique per room via `uq_sim_room_events_room_sequence`, `event_type`, `from_state`, `to_state`, `actor_id`, `actor_role`, `reason`, `metadata_json`, `created_at`).
24. **`simulation_auction_lots`**: Simulation player lots per room (`UNIQUE(room_config_id, player_id)`, `UNIQUE(room_config_id, sequence_number)`, partial unique active lot index `uq_sim_auction_lots_single_active`), persisted UTC `timer_deadline_at` / `paused_remaining_ms`, `pool_origin`, and `SOLD`/`UNSOLD`/`WITHDRAWN` finality constraints.
25. **`simulation_bids`**: Append-only bid history (`ACCEPTED` / `REJECTED`, unique `idempotency_key`, unique accepted sequence `uq_sim_bids_lot_sequence_accepted`) protected by PostgreSQL trigger `trg_simulation_bids_immutable`.
26. **`simulation_room_memberships`**: Explicit ACL memberships granting `participant` or `viewer` access to public/private simulation rooms (`UNIQUE(room_config_id, user_id)`).
27. **`simulation_room_lot_gen_receipts`**: Persistent lot-generation idempotency receipts (`UNIQUE(room_config_id, idempotency_key)`) storing canonical `request_hash` and `created_lot_ids`.
28. **`simulation_event_outbox`**: Transactional publication outbox (`event_id` unique FK to `simulation_room_events.id`, `status` in `PENDING`/`DELIVERED`, bounded retry schedule `ix_sim_event_outbox_pending_schedule`) consumed safely via `FOR UPDATE SKIP LOCKED` by `OutboxPublisherWorker`.

## Database Immutability Triggers

- `trg_franchise_purse_ledger_immutable`: Blocks `UPDATE`/`DELETE` on `franchise_purse_ledger`.
- `trg_simulation_bids_immutable`: Blocks `UPDATE`/`DELETE` on `simulation_bids`.
- `trg_rule_profile_published_immutable`: Blocks mutation/deletion of `published` `rule_profiles`, and acquires `FOR SHARE` on referencing `simulation_room_configs` to block mutation once any room holds `rule_locked_at IS NOT NULL` (even for `provisional` profiles).
- `trg_retention_slab_published_immutable`: Acquires `FOR SHARE` on parent `rule_profiles` / `simulation_room_configs` and blocks `INSERT`/`UPDATE`/`DELETE` on `retention_slabs` whenever the parent `RuleProfile` is `published` or locked by a room (`rule_locked_at IS NOT NULL`).

## Alembic Migration Commands

```powershell
cd backend
alembic upgrade head
alembic downgrade -1
```
