# IPL Auction Arena — Phase 6.8 Scoring Calibration V2 Design Specification

**Date:** 2026-12-02  
**Baseline Commit:** `c900f26` (Phase 6.7.1 approved)  
**Target Revision:** `default_balanced_ipl_v2` (`version = 2`)  
**Preceding Profile:** `default_balanced_ipl_v1` (`version = 1`, preserved immutably)

---

## 1. Part A Audit Findings & Sparse-Data Root Cause

Direct inspection of [auction_analysis.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/services/auction_analysis.py), [analysis.py](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/backend/app/models/analysis.py), [PHASE_6_7_SCORING_QUALITY_RECOMMENDATIONS.md](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/docs/PHASE_6_7_SCORING_QUALITY_RECOMMENDATIONS.md), and [PHASE_6_8_SCORING_V2_PROPOSAL.md](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/docs/PHASE_6_8_SCORING_V2_PROPOSAL.md) establishes:

1. **Root cause of the 8 zero-score ties (`LIVEAI-30556` & partial auctions):**
   - In early-closed simulations (`strict_completion_checks = False`) where only 2–4 lots sell, 8 participating franchises end with **`total_players == 0`**.
   - In V1 `_score_single_franchise`, all 8 categories return `0.00` when `total_players == 0`. Because all 8 empty franchises also share `rule_compliant=False`, `core_balance=0.00`, and `remaining_purse_inr = ₹120.00 Cr`, `TIE_BREAKER_POLICY` accurately ranks all 8 tied at `0.00`.
   - Zero-score ties were therefore caused by **sparse room participation (`total_players == 0`)**, not missing stats or bad weights — however, Stage 2 still sent 8 unnecessary external Gemini API requests for identical empty squads.
2. **Real V1 metadata & normalization gaps on populated squads:**
   - **Empirical DB sparsity (`ipl_auction`):** Out of `1,730` players, `921` (`53.24%`) have no `PlayerSeason` or `PlayerSeasonStatistics` records (`role = unknown`), and `845` (`48.84%`) have `NULL` `nationality_code`.
   - **Missing-stats inversion (`0.70` neutral prior):** `_score_batting_quality` and `_score_bowling_quality` clamp verified weak players down to `0.45`, while missing stats receive `0.70`. Verified players scoring `0.45–0.69` trail completely unverified players (`0.70`).
   - **Role-metadata asymmetry (`-13.58` pt cliff):** Missing stats reduce an 18-player squad by `-0.69` pts (`97.92 -> 97.23`), whereas 6 `unknown`-role players drop the same squad by `-13.58` pts (`97.23 -> 83.65`) because V1 gives `0` units in `squad_composition`, `batting_strength`, `bowling_strength`, and `squad_depth`.
   - **Profile pinning & dispatch gap:** Neither `simulation_room_configs` (pinned room scoring profile) nor `_score_single_franchise` (profile-version evaluator dispatch) separates V1 execution cleanly from V2.

---

## 2. Category Weights & Domain Justification (`Total = 100`)

`default_balanced_ipl_v2` preserves the validated 100-point category allocation (no arbitrary weight manipulation):

| Category Key | Label | Weight | Justification |
|---|---|---:|---|
| `squad_composition` | Squad Composition & Rule Compliance | 20 | Enforces squad size adherence, 4-role diversity (`WK`, `BAT`, `AR`, `BOWL`), rule validity, and purse ledger reconciliation. |
| `batting_strength` | Batting Strength & Depth | 15 | Evaluates batting unit depth (`BAT`, `AR`, `WK`) blended with verified average, strike rate, and run volume. |
| `bowling_strength` | Bowling Strength & Variety | 20 | Weighted above batting (`20` vs `15`) because 20 overs require 5 specialist options and bowling economy/wickets carry scarcity value in IPL auctions. |
| `all_rounder_balance` | All-Rounder Balance | 10 | Captures flexible dual-role balance reducing fifth-bowler exposure without burning extra overseas slots. |
| `wicketkeeper_coverage` | Wicketkeeper Coverage | 5 | Weighted at `5` because legal squads need only `1–2` keepers compared to `4–6` batters/bowlers. |
| `overseas_balance` | Overseas Player Balance | 10 | Enforces overseas slot limits and domestic Playing XI feasibility (`playing_xi_size - max_overseas_in_xi`). |
| `squad_depth` | Squad Depth & Role Coverage | 10 | Separates 11-player cores from complete 18+ injury-resilient squads across specialist roles. |
| `purse_utilization` | Purse Utilization & Auction Efficiency | 10 | Rewards healthy capital deployment (`70%–98%`), disciplined per-player cost, and exact ledger reconciliation. |

---

## 3. V2 Mathematical Calibration & Missing-Data Rules

Let $N = \text{total\_players}$, $M = \text{min\_squad\_size}$, and $U = \text{unknown\_unclassified}$:

### 3.1 Missing-Statistics Calibration (`_V2_NEUTRAL_STATS_FACTOR = 0.55`)
- Missing-stat prior in V2 is set strictly to **`0.55`** (including missing sub-fields inside `_score_batting_quality_v2` / `_score_bowling_quality_v2`).
- Verified performers stay clamped on `[0.45, 1.00]`, ensuring verified solid/good players (`>= 0.60`) always outscore unverified zero-stat players (`0.55`), while unavailable stats are never punished with `0.00`.

### 3.2 Conservative `0.30` Unknown-Role Allocation & Fairness Safeguards
To prevent `-13.58`-pt drops while **guaranteeing verified specialists strictly dominate `unknown`-role players** (no artificial inflation):
1. **Batting Strength (15):**
   - $\text{batting\_units}_{v2} = \text{BAT} + 0.65 \cdot \text{AR} + 0.60 \cdot \text{WK} + 0.30 \cdot U$.
   - `0.30 < 0.60`, so `unknown` contributes less than even a wicketkeeper's batting weight.
   - Effective candidate denominator includes `len(batting_candidates) + 0.50 * U` so unknown roles also attenuate stat-confidence proportionally toward `0.55`.
2. **Bowling Strength (20):**
   - $\text{bowling\_units}_{v2} = \text{BOWL} + 0.60 \cdot \text{AR} + 0.30 \cdot U$.
   - Breadth factor (`1.00` if verified `BOWL >= 4, AR >= 2`; `0.88` if `BOWL >= 3` or `BOWL + AR >= 5`; else `0.68`) is evaluated strictly on **verified** specialists, with a bounded plausibility boost (`<= 0.78`) only when $U \ge 2$ fills roster depth without hitting full specialist breadth (`0.88`/`1.00`).
3. **All-Rounder Balance (10):**
   - $\text{ar\_eff} = \min\!\big(3,\ \text{AR} + \min(1.50,\ 0.25 \cdot U)\big)$, capped so unknown-only squads can earn at most `0.50` (`5.00 / 10`).
4. **Wicketkeeper Coverage (5):**
   - `>= 2 WK -> 1.00`, `1 WK -> 0.85`, `0 WK` with $U > 0 \rightarrow \min(0.45,\ 0.25 + 0.05 \cdot U)$, `0 WK` & $U = 0 \rightarrow 0.00$ (capped strictly below 1 verified WK `0.85`).
5. **Squad Composition (20) & Squad Depth (10):**
   - Uncovered diversity buckets out of `{WK>=1, BAT>=3, AR>=2, BOWL>=4}` receive `0.35` fractional credit per uncovered bucket up to `floor(U / 2)` uncovered buckets (`< 1.00` per bucket). The same `0.35` cap applies to uncovered role slots inside `squad_depth`.
6. **Overseas Balance (10):**
   - Cap breaches (`effective_os > max_overseas_players`) stay at `0.25`.
   - Compliant squads with unverified nationalities apply uncertainty factor `0.80 + 0.20 * nat_cov` and explicitly disclose unverified nationality counts in `limitations[]`.
7. **Purse Utilization (10):**
   - Unchanged healthy spending & cost-efficiency curves + hard `0.00` gate when `ledger_reconciled = False` or `total_players == 0`.

### 3.3 Separate Coverage & Confidence Disclosure Metrics
For every franchise, V2 persists inside `data_coverage` JSONB (exposed independently of the `0.00–100.00` score):
- `role_coverage_pct` ($100 \times (N - U)/N$)
- `nationality_coverage_pct` ($100 \times \text{verified\_nats}/N$)
- `stats_coverage_pct` ($100 \times \text{players\_with\_stats}/N$)
- `overall_coverage_pct` $= \text{round}_2\big(100 \times (0.45 \cdot \text{role\_cov} + 0.35 \cdot \text{stats\_cov} + 0.20 \cdot \text{nat\_cov})\big)$
- `confidence_tier` & `evidence_sufficient`:
  - `EMPTY_SQUAD` (`INSUFFICIENT` tier, `evidence_sufficient=False`) when `N == 0`
  - `LIMITED` (`evidence_sufficient=False`) when `N < ceil(M / 2)` or `overall_coverage_pct < 35%`
  - `MODERATE` (`evidence_sufficient = (role_cov >= 0.50 and N >= ceil(M / 2))`) when `35% <= overall_coverage_pct < 75%` or `N < M`
  - `HIGH` (`evidence_sufficient=True`) when `overall_coverage_pct >= 75%` and `N >= M`

### 3.4 Deterministic Empty-Squad Short-Circuit (V2 Stage 2)
When `profile.profile_name == "default_balanced_ipl_v2"` (or `profile.version >= 2`) and a franchise finishes with `total_players == 0`:
- `execute_analysis_run` synthesizes a compliant `GeminiFranchiseAnalysisOutput` locally (`ai_status = "COMPLETED"`, `ai_model = "deterministic-empty-squad-v2"`) clearly stating `0` players were acquired without spending Gemini quota.

---

## 4. Database Schema & Safe Migration Plan

- **Alembic revision (`d8e3f21b9a04`, revises `c7b2e19a4f10`):**
  1. Add nullable `scoring_profile_id` (`UUID`, FK -> `auction_scoring_profiles.id`, `ON DELETE RESTRICT`, indexed) to `simulation_room_configs`.
  2. Keep `default_balanced_ipl_v1` (`id = 66000000-0000-4000-8000-000000000001`, `version = 1`) completely untouched in weights/name/description; set `active = false`.
  3. Insert `default_balanced_ipl_v2` (`id = 66000000-0000-4000-8000-000000000002`, `version = 2`, `active = true`).
  4. Backfill existing `simulation_room_configs` rows (`WHERE scoring_profile_id IS NULL`) to **`66000000-0000-4000-8000-000000000001` (`default_balanced_ipl_v1`)**.
  5. Leave existing `auction_analysis_runs` and `auction_franchise_analyses` untouched.
- **Non-Destructive Downgrade & Recovery Behavior (`downgrade()`):**
  - Drops index, FK constraint, and `scoring_profile_id` column from `simulation_room_configs`.
  - Sets `default_balanced_ipl_v2` `active = false` and restores `default_balanced_ipl_v1` (`active = true`).
  - **Preserves completed V1 and V2 records:** Only deletes the `default_balanced_ipl_v2` profile row when **zero** `auction_analysis_runs` reference it (`AND NOT EXISTS (...)`); whenever any V2 analysis run exists, the inactive V2 profile row stays intact so zero completed V1 or V2 `auction_analysis_runs` / `auction_franchise_analyses` are deleted.
  - **Unavoidable Schema Consequence & Recovery Procedure:** Reversing to `c7b2e19a4f10` drops the room-level pin (`simulation_room_configs.scoring_profile_id`), so un-analyzed rooms fall back to the active profile (`v1`). Before any production downgrade, operators must take a custom dump (`pg_dump -U auction -d ipl_auction -F c -f pre_downgrade.dump`), verify it via `pg_restore --list`, and recover via `pg_restore` or re-applying `alembic upgrade head` if room pinning needs restoration.
