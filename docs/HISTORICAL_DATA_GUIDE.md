# Historical IPL Data Architecture & Ingestion Guide

## 1. Core Data Separation Principles
- **Persistent Player Identity (`players`) vs. Season Participation (`player_seasons`)**: Each cricketer has one persistent `Player` row linked to many season-scoped `PlayerSeason` rows.
- **Auction Registration (`auction_player_entries`) vs. Match Participation (`matches` / `player_match_statistics`)**: Registering for an auction does not imply playing a match, and playing a match (e.g., via retention or injury replacement) does not imply auction registration.
- **Preserved Historical Franchise Identities (`franchises` + `season_franchises`) vs. Simulation Lineup (`auction_mode_franchises`)**: Historical team participation preserves renamed and discontinued teams, while simulation modes bind to the 10 active franchises (`CSK`, `MI`, `RCB`, `KKR`, `RR`, `SRH`, `DC`, `PBKS`, `GT`, `LSG`).

## 2. Verification & Status Taxonomy
- **`data_status` / `source_status` / `reliability_status`**: `VERIFIED`, `PARTIALLY_VERIFIED`, `UNVERIFIED`, `MISSING`.
- **`auction_status`**: `SOLD`, `UNSOLD`, `WITHDRAWN`, `NOT_SOLD`, `UNKNOWN`. Unverified or missing entries are never coerced to `UNSOLD`, and missing prices remain `NULL`.

## 3. Supported Importers (`backend/app/ingestion/`)
- `HistoricalIngestionService`: Generic CSV (`load_records_from_csv`), JSON (`load_records_from_json`), and iterable importer with identity reconciliation, integer monetary checks, per-row nested savepoints, `DataSource` attribution, and `DataImportJob` logging.
- `app.ingestion.cricsheet`: ODC-By licensed Cricsheet `people.csv` + `ipl_json` match/player/statistics importer (`2008–2026`).
- `app.ingestion.auction_2024_mit`: Deduplicated MIT-licensed 2024 IPL auction CSV importer (`PARTIALLY_VERIFIED`).
- `app.ingestion.wikipedia_auctions`: CC BY-SA 4.0 MediaWiki HTML table importer (rowspan-aware, USD vs INR-Lakh safe) for `2008`–`2023` and `2025`–`2026`, skipping already-populated years (preserving the 331 MIT 2024 entries).
- `app.ingestion.completeness`: Generates year-by-year (2008–2027) auction completeness and provenance reports exposed at `GET /api/v1/auction-completeness`.

See [docs/HISTORICAL_DATA_COMPLETENESS.md](HISTORICAL_DATA_COMPLETENESS.md) for current season-by-season import coverage and license notes.
