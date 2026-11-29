# Mode Configuration — Vintage & Fiery (Phase 2.5)

IPL Auction Arena defines two simulation auction modes while preserving all historical IPL season participation records separately.

## 1. Configured Modes

| Mode Code | Display Name | Player Pool Year Range | Provisional Years | Active Simulation Franchises |
|---|---|---|---|---|
| `vintage` | Vintage Mode | 2008 – 2017 (inclusive) | None | 10 current IPL franchises |
| `fiery` | Fiery Mode | 2018 – 2027 (inclusive) | 2027 (`UNVERIFIED`) | 10 current IPL franchises |

## 2. Active Simulation Franchises (Both Modes)
Both `vintage` and `fiery` select from the 10 active simulation franchises via `auction_mode_franchises`:
1. `CSK` — Chennai Super Kings
2. `MI` — Mumbai Indians
3. `RCB` — Royal Challengers Bengaluru
4. `KKR` — Kolkata Knight Riders
5. `RR` — Rajasthan Royals
6. `SRH` — Sunrisers Hyderabad
7. `DC` — Delhi Capitals
8. `PBKS` — Punjab Kings
9. `GT` — Gujarat Titans
10. `LSG` — Lucknow Super Giants

## 3. Historical vs. Simulation Separation
- **Historical franchise participation (`season_franchises`)**: Preserves the exact historical teams that played each IPL season (`DD`, `KXIP`, `DCH`, `KTK`, `PWI`, `RPS`, `GL`, etc.) and records `winning_franchise_id` on `AuctionPlayerEntry` against the historical winning franchise.
- **Simulation franchises (`auction_mode_franchises`)**: Configures the 10 selectable teams inside Vintage and Fiery auction rooms regardless of the historical year range.
- **Strict year-range isolation**: `GET /api/v1/modes/{mode_id}/players` enforces `pool_start_year <= AuctionEvent.auction_year <= pool_end_year`, preventing cross-mode leakage.
