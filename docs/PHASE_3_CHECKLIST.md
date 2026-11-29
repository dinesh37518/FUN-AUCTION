# Phase 3 Verification Checklist — Versioned Season Rules and Retention Engine

## Schema & Migrations
- [x] Extended `RuleProfile` (`backend/app/models/governance.py`) with `mode_id`, `source_id`, `name`, `is_simulation_preset`, integer INR `purse_cap_inr`, squad/overseas/Playing XI caps (`min_squad_size`, `max_squad_size`, `max_overseas_players`, `playing_xi_size`, `max_overseas_in_xi`), retention/RTM caps (`max_retentions`, `max_capped_retentions`, `max_uncapped_retentions`, `max_overseas_retentions`, `max_rtm_cards`, `rtm_enabled`), and 11 DB check constraints.
- [x] Added Phase 3 tables (`backend/app/models/rules.py`): `retention_slabs`, `simulation_room_configs`, `simulation_franchise_states`, `retention_choices`, and append-only `franchise_purse_ledger`.
- [x] Created Alembic revision `0b2dc86842c9` with reversible `upgrade()`/`downgrade()` and PostgreSQL trigger `trg_franchise_purse_ledger_immutable` (`prevent_franchise_purse_ledger_mutation()`) blocking `UPDATE`/`DELETE` on `franchise_purse_ledger`.

## Versioned Rules, Presets & 2027 Safeguards
- [x] Seeded `Vintage Mode Simulation Preset v1` (`ipl_2015`, ₹63 Cr, 16–27 squad, 9 OS, 5 retentions, 2 RTM, 5 slabs), `Fiery Mode Simulation Preset v1` (`ipl_2025`, ₹120 Cr, 18–25 squad, 8 OS, 6 retentions, `combined_retention_rtm_cap=6`, 7 slabs), and `IPL 2027 Provisional Placeholder v1` (`ipl_2027_provisional`, `status="provisional"`, `source_status="UNVERIFIED"`).
- [x] Guardrails reject publishing provisional 2027 rules as verified (`422`), invalid squad/XI/overseas bounds (`422`), and retention slab totals exceeding `purse_cap_inr` (`422`).
- [x] Preserved all Phase 2.6.1 historical data (`1,917` auction entries, `1,105` canonical players, `1,243` matches, `176` `season_franchises`) untouched.

## Retention Engine, Immutable Ledger & Eligibility APIs
- [x] Transactional `apply_retention_choice` and `release_retention_choice` using `SELECT ... FOR UPDATE`, idempotency keys, slot/category/overseas limits, and append-only `franchise_purse_ledger` writes (`INITIAL_PURSE_CREDIT`, `RETENTION_DEDUCTION`, `RETENTION_RELEASE_REFUND`).
- [x] Auction pool eligibility, RTM eligibility, and squad/Playing XI validator (`POST /api/v1/simulation-rooms/{room_id}/validate-eligibility`).
- [x] Mounted Phase 3 endpoints in `backend/app/api/v1/rules.py` and UI explorer in `frontend/app/components/RulesPanel.tsx`.
