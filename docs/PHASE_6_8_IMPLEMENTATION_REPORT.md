# IPL Auction Arena — Phase 6.8 Implementation Report (`default_balanced_ipl_v2`)

**Date:** 2026-12-02  
**Baseline Commit:** `c900f26` (Phase 6.7.1)  
**Alembic Revision:** `d8e3f21b9a04` (upgraded from `c7b2e19a4f10`)  
**Push Status:** Committed locally on `main`; **awaiting explicit user approval before pushing to GitHub**.

---

## 1. Executive Summary

Phase 6.8 implemented, migrated, and validated **`default_balanced_ipl_v2` (`version = 2`)** without altering `default_balanced_ipl_v1` (`version = 1`) math, weights, historical IPL records, or completed V1 analysis results:

- **`default_balanced_ipl_v2` (`version=2`):** Seeded via backward-compatible Alembic migration [d8e3f21b9a04](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/alembic/versions/d8e3f21b9a04_phase_6_8_v2_scoring_profile_and_room_pinning.py) (`active=true`), defaulting **newly created auction rooms** to V2 while backfilling pre-existing rooms onto **`default_balanced_ipl_v1`** (`version=1`).
- **Calibrated V2 Evaluator & Version Dispatch:** [auction_analysis.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/services/auction_analysis.py) preserves `_score_single_franchise_v1` unmodified and dispatches `_score_single_franchise_v2` explicitly by scoring profile name/version.
- **Calibrated Missing-Data Strategy:** Uses **`0.55`** (`_V2_NEUTRAL_STATS_FACTOR`) for missing historical stats, conservative **`0.30`** unknown-role allocation with capped AR/WK/diversity safeguards, bounded overseas nationality uncertainty (`0.80 + 0.20 * nat_cov`), and independent evidence coverage metrics (`overall_coverage_pct`, `confidence_tier`, `evidence_sufficient`).
- **Deterministic Empty-Squad AI Short-Circuit:** Under V2, `0`-player franchises receive `deterministic-empty-squad-v2` structured explanations (`ai_status="COMPLETED"`) without spending external Gemini API quota.
- **UI Transparency:** [AuctionAnalysisPanel.tsx](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/frontend/app/components/AuctionAnalysisPanel.tsx) renders `{scoring_profile_name} (v{scoring_profile_version})`, V1 vs V2 methodology summary, `Data Cov %`, `Role Cov %`, `Stats Cov %`, `Nat Cov %`, `Confidence` badges, and insufficient-evidence disclosures.

---

## 2. Audit & Root Cause Summary

Full mathematical specification lives in [PHASE_6_8_SCORING_V2_DESIGN.md](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/docs/PHASE_6_8_SCORING_V2_DESIGN.md):

1. **Zero-score ties (`LIVEAI-30556`):** Confirmed to originate from abbreviated `0`-player franchise participation (`total_players == 0`), where all 8 categories score `0.00` and untouched purses tie identically. V2 preserves `0.00` competition tie-breaking while short-circuiting Stage 2 external Gemini calls on empty rosters.
2. **V1 Metadata & Normalization Defects:** V1's `_NEUTRAL_STATS_FACTOR = 0.70` allowed unverified zero-stat players to outscore verified struggling players (`0.45–0.69`), while `role = unknown` (`921 / 1,730` players) caused `-13.58`-pt penalties relative to missing stats (`-0.69` pts).

---

## 3. Weight Justification (`Total = 100`)

`default_balanced_ipl_v2` keeps the domain-balanced `(20, 15, 20, 10, 5, 10, 10, 10)` allocation:
- `squad_composition (20)`: roster size, 4-role diversity, rule validation, and ledger integrity.
- `batting_strength (15)` & `bowling_strength (20)`: T20 auctions place higher scarcity value on 5 bowling options + economy/wickets (`20`) than raw top-order batting (`15`).
- `all_rounder_balance (10)` & `wicketkeeper_coverage (5)`: dual-discipline flexibility (`10`) vs single-position wicketkeeping (`5`).
- `overseas_balance (10)`, `squad_depth (10)`, `purse_utilization (10)`: XI overseas feasibility, bench resilience, and reconciled capital efficiency.

---

## 4. Database Backup, Migration & API Changes

- **Pre-Migration Backup Verified:** `backups/pre_phase_6_8/ipl_auction_pre_phase_6_8_20261202_085842.dump` (`pg_restore --list`, 296 TOC entries).
- **Schema Migration ([d8e3f21b9a04](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/alembic/versions/d8e3f21b9a04_phase_6_8_v2_scoring_profile_and_room_pinning.py)):**
  - Adds nullable `simulation_room_configs.scoring_profile_id` FK (`ON DELETE RESTRICT`).
  - Sets `default_balanced_ipl_v1` `active = false` (weights/name/description untouched), inserts `default_balanced_ipl_v2` (`active = true`), and backfills existing rooms to `V1`.
  - **Non-destructive downgrade verified cleanly:** Drops `simulation_room_configs.scoring_profile_id`, sets `V2` inactive, restores `default_balanced_ipl_v1` (`active = true`), deletes `V2` profile *only* when unreferenced (`NOT EXISTS`), and preserves all completed V1 and V2 `auction_analysis_runs` / `auction_franchise_analyses`. Before any production downgrade (which irreversibly removes room-level `scoring_profile_id` pins on un-analyzed rooms), take & verify a `pg_dump -F c` backup (`pg_restore` recovers full room pinning).
- **API & Schema Additions:**
  - `POST /api/v1/simulation-rooms` ([rules.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/api/v1/rules.py)): optional `scoring_profile_name` / `scoring_profile_version` in [SimulationRoomCreate](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/schemas/arena.py); defaults to active `V2`.
  - `POST /api/v1/simulation-rooms/{room_id}/analysis/retry` ([analysis.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/api/v1/analysis.py)): optional `scoring_profile_name` / `scoring_profile_version` query parameters supporting explicit V1-to-V2 immutable `analysis_version` creation without mutating V1 records.
  - [DataCoverageSummaryRead](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/schemas/arena.py): backward-compatible `overall_coverage_pct`, `confidence_tier`, and `evidence_sufficient`.

---

## 5. Verification Results (All Run After Final Code Edits)

| Suite / Check | Result | Scope |
|---|---|---|
| Full backend suite (`.\.venv\Scripts\pytest.exe -q --tb=short`) | **`70 passed`** (`0` failed, `0` skipped; `113.66s`) | Phases 1–6.8 including synthetic calibration, Alembic upgrade/downgrade roundtrip, V1/V2 isolation, Gemini unavailable/malformed, and live multiplayer WebSocket E2E |
| Phase 6.8 test suite ([test_phase_6_8_scoring_v2.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/tests/test_phase_6_8_scoring_v2.py)) | **`4 passed`** | Covers synthetic benchmarks (`SYN-P68`), missing batting/bowling/role/nationality/sparse/overseas/ledger/ties/determinism, V2 default room pinning, empty short-circuit, V1 retry isolation, migration roundtrip, and multiplayer WS E2E |
| Frontend tests (`npm test`) | **`20 passed`** (`0` failed, `0` skipped) | Sync, reports, UX, Phase 6.6 analysis UI, plus new Phase 6.8 V2 profile/coverage/confidence assertions in [squadReports.test.mjs](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/frontend/tests/squadReports.test.mjs) |
| Frontend lint (`npm run lint`) | **`0` errors, `0` warnings** | Full TypeScript/Next.js codebase |
| Frontend TypeScript (`npx tsc --noEmit`) | **`0` errors** | Strict typecheck |
| Frontend production build (`npm run build`) | **`exit 0`** | Next.js `15.5.29` static/client compilation |
| Primary DB (`ipl_auction`) post-upgrade | Unchanged historical data | `players=1730`, `matches=1243`, `auction_player_entries=1917`, `alembic=d8e3f21b9a04`, V1 preserved & V2 active |

---

## 6. Logical Commit Sequence (`c900f26..HEAD`)

1. `32f0cbc` — `docs: add Phase 6.8 scoring v2 design specification`
2. `b66029d` — `feat: add V2 scoring profile, room profile pinning, and migration`
3. `b0391b0` — `feat: implement deterministic V2 scoring evaluator and version dispatch`
4. `ce3226c` — `feat: add scoring profile selection to room creation and analysis retry APIs`
5. `5b16f06` — `feat: add V2 profile, overall coverage, and confidence indicators to analysis UI`
6. Tests & implementation report commit cleanly staged and verified locally (not pushed yet pending user approval).

---

## 7. Known Limitations

1. Empirical Cricsheet source coverage (`921 / 1,730` missing `PlayerSeason` roles and `845 / 1,730` missing `nationality_code`) reflects genuine upstream dataset limits; Phase 6.8 discloses these percentages transparently rather than fabricating data.
2. Live Chrome visual verification and cloud deployment remain intentionally out of scope until user approval.
