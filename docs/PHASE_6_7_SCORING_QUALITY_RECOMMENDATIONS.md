# IPL Auction Arena — Phase 6.7 Scoring-Quality Investigation & Recommendations

**Date:** 2026-11-29  
**Scope:** Stage E — Mathematical fairness, missing-metadata sensitivity, coverage visibility, and proposed `v2` calibration for `auction_analysis.py`  
**Status:** Audit Recommendation Only — **No scoring weights or ranking logic modified in Phase 6.7**

---

## 1. Current Scoring Behavior

The deterministic evaluator (`backend/app/services/auction_analysis.py`, active scoring profile `default_balanced_ipl_v1` v1) scores every participating franchise in a `COMPLETED` room on a 0.00–100.00 `Decimal` scale (`ROUND_HALF_UP`) across 8 weighted categories totaling 100 points:

| Category Key | Label | Weight | Core Formula Inputs |
|---|---|---:|---|
| `squad_composition` | Squad Composition & Rule Compliance | 20 | `total_players / min_squad_size`, 4-role diversity hits (`WK >= 1`, `BAT >= 3`, `AR >= 2`, `BOWL >= 4`), `validation.valid`, `ledger_reconciled` |
| `batting_strength` | Batting Strength & Depth | 15 | Batting units (`BAT + 0.65*AR + 0.60*WK`), blended with historical runs/avg/SR quality and `0.70` neutral stats baseline |
| `bowling_strength` | Bowling Strength & Variety | 20 | Bowling units (`BOWL + 0.60*AR`), multi-specialist breadth (`0.68`/`0.88`/`1.00`), historical wickets/economy/avg blended with `0.70` neutral baseline |
| `all_rounder_balance` | All-Rounder Balance | 10 | Verified `all_rounder` count vs target `3` (or fixed `0.25` fallback if 0 verified ARs and `unknown > 0`) |
| `wicketkeeper_coverage` | Wicketkeeper Availability | 5 | `1.00` (>=2 WKs), `0.82` (1 WK), `0.25` (0 WKs + `unknown > 0`), `0.00` otherwise |
| `overseas_balance` | Overseas Player Balance | 10 | Overseas utilization vs target, XI domestic feasibility, penalty to `0.25` if cap exceeded |
| `squad_depth` | Squad Depth & Role Coverage | 10 | XI readiness (`0.45`), reserve bench slots (`0.30`), non-zero specialist role categories covered (`0.25`) |
| `purse_utilization` | Purse Utilization & Auction Efficiency | 10 | Spent fraction (sweet spot `>= 0.70` and `<= 0.98`), avg cost vs balanced target, `ledger_reconciled` |

Competition ranking follows `TIE_BREAKER_POLICY`:
`deterministic_score_desc,rule_compliant_desc,core_balance_desc,remaining_purse_desc,shared_rank_on_tie`.

---

## 2. Empirical Database Coverage Baseline (`ipl_auction`)

Measured directly from PostgreSQL 16 (`ipl_auction`):

- `players`: **1,730** total; **885** (`51.16%`) have `nationality_code`; **845** (`48.84%`) have `NULL` nationality.
- `player_seasons`: **3,354** rows covering **809 / 1,730** (`46.76%`) distinct players:
  - `role` breakdown: `all_rounder=1,138`, `bowler=1,061`, `batter=868`, `wicket_keeper=165`, `unknown=122`.
  - Unpopulated columns across all `3,354` rows: `batting_style=0`, `bowling_style=0`, `is_overseas=0`, `is_capped=0`.
- `player_season_statistics`: **3,354** rows covering **809 / 1,730** (`46.76%`) players (`batting_average` populated on `2,655`, `economy_rate` populated on `2,200`).
- **Critical implication:** **921 / 1,730** (`53.24%`) players (primarily auction-registered/uncapped/unmatched historical entrants) have **no `PlayerSeason` or `PlayerSeasonStatistics` records**, causing them to enter simulations as `role = unknown` (`None`) with zero historical statistics.

---

## 3. Evaluation Against Section 8 Criteria

1. **How missing player statistics affect scores:**
   In `batting_strength` (`auction_analysis.py:596-608`) and `bowling_strength` (`630-645`), verified stats contribute up to `35%` (`bat_quality`) or `20%` (`bowl_quality`), while unverified stats use `_NEUTRAL_STATS_FACTOR = 0.70`. However, `_score_batting_quality` (`448-468`) clamps weak verified batters down to `0.45`. Consequently, a player with **zero stats** (`0.70`) outscores a verified struggling specialist (`0.45–0.65`) — creating a modest "missing-stats advantage" on quality sub-factors.

2. **Whether incomplete squads are unfairly penalized:**
   No — penalizing incomplete squads (e.g., <18 players) is intentional so a team buying 1 star does not outrank a compliant 18-player roster. However, the steep cliff between partial auctions (e.g., 1–2 players scoring `13.64`–`17.88`) and compliant rosters makes partial test/early-closed auctions noisy.

3. **Whether eight identical zero-score teams provide useful ranking information:**
   In `LIVEAI-30556` (2-lot QA auction), `CSK` (`17.88`), `MI` (`13.64`), and 8 teams with 0 players (`0.00`, tied `#3`) matched competition rules strictly (`remaining_purse_desc` was identical `₹120.00 Cr`). While accurate for 0-player teams, tying all 8 at `0.00` offers little diagnostic insight when an auction ends prematurely with very few lots sold (and adds 8 redundant Gemini calls explaining zero-player squads).

4. **Whether missing metadata is treated consistently:**
   **No — there is an asymmetry between missing statistics and missing roles:**
   - Missing **stats** use a generous `0.70` neutral baseline (`-0.69` pt impact across an 18-player squad).
   - Missing **role (`unknown`)** adds `0` credit in `squad_composition`, `batting_strength`, `bowling_strength`, and `squad_depth`, and only fixed `0.25` when count is 0 in `all_rounder_balance` / `wicketkeeper_coverage` (`-13.58` pt drop for 6 unknown-role players).

5. **Whether coverage information is sufficiently visible:**
   Coverage percentages (`role_coverage_pct`, `nationality_coverage_pct`, `stats_coverage_pct`) and `limitations[]` are stored cleanly in JSONB and rendered in `AuctionAnalysisPanel.tsx` (`Stats Cov: X%` on leaderboard rows + `Data Coverage & Limitations` card on team detail). However, on initial glance, only `Stats Cov` is shown per leaderboard row (`role_coverage_pct` requires clicking into the detail panel).

6. **Whether users can distinguish a genuinely weak squad from insufficient data:**
   Only partially on the leaderboard: a 66%-role-coverage strong squad (`83.65`) and a 100%-role-coverage weak squad (`~83.5`) look indistinguishable by headline rank/score until inspecting the detail card's `Data Coverage & Limitations` section or Gemini narrative.

7. **Whether scores are comparable across franchises with different data coverage:**
   Directly comparable when `role_coverage_pct` is high (`97.92` vs `97.23`), **NOT fairly comparable** when two teams differ significantly in `role_coverage_pct` (`53.24%` of DB players lack verified `PlayerSeason` roles).

---

## 4. Reproducible Deterministic Examples

Executed directly via `auction_analysis._score_single_franchise` (`stage_dg_load_and_resilience.py`) against identical 18-player rosters (`2 WK, 6 BAT, 4 AR, 6 BOWL`, `6 OS`, `₹108 Cr` spent / `₹12 Cr` left, rule compliant):

| Scenario | Deterministic Score | Role Coverage | Stats Coverage | Disclosed Limitations |
|---|---:|---:|---:|---|
| Full verified 18-player squad | **97.92 / 100** | `100.00%` | `100.00%` | None (`[]`) |
| Identical 18 players, 0 verified stats | **97.23 / 100** | `100.00%` | `0.00%` | `18/18` missing stats disclosed (`-0.69` pts) |
| Identical 18 players, 6 `unknown` roles + 0 stats | **83.65 / 100** | `66.67%` | `0.00%` | `6` unverified roles + `18/18` missing stats (`-14.27` pts total) |
| Live E2E QA partial auction (`CSK` 1 AR vs `MI` 1 BAT vs 8 empty) | **CSK 17.88 / MI 13.64 / Others 0.00** | `CSK 100% / MI 100% / Others 0%` | `0.00%` | Incomplete squad `1/18`, 0 stats, 8 tied `#3` |

---

## 5. Recommended `v2` Improvements (Requires Explicit Approval)

1. **Dual Metric Presentation (`Authoritative Score` + `Confidence Band / Badge`):**
   Keep a single deterministic leaderboard rank, but surface a visible **`Role Cov` / `Confidence` badge** (`HIGH` >= 85%, `MODERATE` 50–84%, `LIMITED` < 50%) right on each leaderboard row when any franchise has `role_coverage_pct < 100%` or `stats_coverage_pct < 50%`.
2. **Proportional Unknown-Role Allocation in `default_balanced_ipl_v2` (Prospective Only):**
   Instead of treating unverified `role=unknown` auction registrants as contributing `0` batting/bowling units, allocate a conservative pro-rated expectation weight (e.g., `0.35` batting / `0.35` bowling / `0.15` AR fractional credit capped by `unknown_unclassified` count, strictly disclosed) so missing Cricsheet linkage does not create an artificial `-13.6` point cliff relative to equally uncertain players.
3. **Neutral Baseline Calibration (`0.58`–`0.62` instead of `0.70`):**
   Lower `_NEUTRAL_STATS_FACTOR` slightly from `0.70` to `0.60` so verified average/good performers always rank equal to or slightly above completely unverified players.
4. **Empty-Squad Narrative Short-Circuit (Quota Optimization):**
   For franchises with `total_players == 0` in partially completed QA/early-closed rooms, synthesize a deterministic static fallback summary (`ai_status="COMPLETED"` or `"NOT_APPLICABLE_EMPTY"`) without burning live Gemini API calls across 8 identical `0.00`-point empty teams.

---

## 6. Backward Compatibility & Proposed Tests

- **Version Isolation:** Never overwrite `default_balanced_ipl_v1` (`v1`); publish any approved changes strictly as a new immutable row `default_balanced_ipl_v2` (`version=2`) in `auction_scoring_profiles`. Previously persisted `auction_analysis_runs` retain their pinned `scoring_profile_id` and `v1` scores untouched.
- **Proposed Tests (Pre-Implementation):**
  1. Verify verified `0.62+` performers strictly tie or outscore zero-stat peers in `v2`.
  2. Verify `v1` completed rooms still recompute identically under `v1` on replay/verification.
  3. Verify `0`-player franchises skip external Gemini quota without breaking 10-team leaderboard completeness.
