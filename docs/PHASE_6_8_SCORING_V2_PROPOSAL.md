# IPL Auction Arena — Phase 6.8 Proposal: Versioned Scoring Calibration (`default_balanced_ipl_v2`)

**Status:** Proposed for future Phase 6.8 review (**NOT implemented in Phase 6.7.1**)  
**Reference Analysis:** [PHASE_6_7_SCORING_QUALITY_RECOMMENDATIONS.md](file:///c:/Users/Dineshkumar%20M/Downloads/FUN%20AUCTION/docs/PHASE_6_7_SCORING_QUALITY_RECOMMENDATIONS.md)

---

## 1. Objective
Address the scoring asymmetries identified during Phase 6.7 without retroactively modifying any historical IPL records or already-completed `default_balanced_ipl_v1` simulation runs.

## 2. Proposed Changes (Gated Behind Approval)
1. **New Immutable Scoring Profile (`default_balanced_ipl_v2`, `version=2`):**
   - Preserve `default_balanced_ipl_v1` (`version=1`) untouched in `auction_scoring_profiles`.
   - Activate `v2` via an explicit Alembic migration or admin CLI activation step.
2. **Calibrated Neutral Baselines in `v2`:**
   - Lower missing-statistics neutral factor from `0.70` to `0.60` so verified average performers do not trail zero-stat players.
   - Apply bounded pro-rated expectation weights for `unknown`-role auction registrants instead of zero-credit role penalties where Cricsheet season roles are absent (`921/1,730` players).
3. **Zero-Player Franchise Optimization:**
   - Synthesize deterministic non-Gemini summaries for empty `0`-player squads (`squad_size == 0`) so partial test/abbreviated auctions avoid consuming API quota on tied `0.00`-point teams.
4. **Leaderboard Coverage Badges:**
   - Display `Role Cov %` + confidence badge (`HIGH`/`MODERATE`/`LIMITED`) alongside `Stats Cov %` directly on leaderboard rows in `AuctionAnalysisPanel.tsx`.

## 3. Acceptance Criteria When Approved
- Existing `v1` `AuctionAnalysisRun` records continue returning original `v1` scores unchanged.
- Verified `0.62+` squads strictly outscore zero-stat counterparts under `v2`.
- Backward-compatibility and determinism unit tests verify both `v1` replay and `v2` scoring runs.
