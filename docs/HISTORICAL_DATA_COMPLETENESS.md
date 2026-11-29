# Historical IPL Data Completeness & Provenance Report (Phase 2.6)

## 1. Researched & Audited Data Sources

| Source | License | Commercial Use Notes | Coverage Imported | Reliability |
|---|---|---|---|---|
| **Cricsheet IPL Match Archive & People Register** (`cricsheet.org`) | **ODC-By** (Open Data Commons Attribution) | Commercial reuse allowed with Cricsheet attribution & license notice intact | `1,243` matches (`2008`–`2026`), `1,105` players, `27,909` match stats, `3,354` season stats | `VERIFIED` |
| **Wikipedia IPL Auction & Personnel Changes Archive** (`en.wikipedia.org`) | **CC BY-SA 4.0** | Commercial reuse & adaptation allowed with attribution and ShareAlike | `1,586` auction entries across `2008`–`2023` & `2025`–`2026` (`1,572 SOLD`, `14 UNSOLD` in 2008) | `PARTIALLY_VERIFIED` |
| **abhi227070 IPL 2024 Auction Dataset** (`github.com`) | **MIT License** | Permissive; keep copyright/MIT notice intact | `331` deduplicated 2024 entries (`72 SOLD`, `259 UNSOLD`) | `PARTIALLY_VERIFIED` |
| **Official IPL / BCCI Publications** (`iplt20.com` / `documents.iplt20.com`) | **Proprietary BCCI Terms** | Media/News Access & Terms restrict unauthorized scraping/commercial redistribution | **Not imported** (respected licensing boundaries) | N/A |
| **Unlicensed Multi-Year GitHub CSVs** (`Foridur3210`, `nidhi988`, `rixabhh`, `saishivaniv`) | **No explicit license** | Cannot verify redistribution/commercial rights | **Excluded** | N/A |

## 2. Year-by-Year Auction Completeness (2008–2027)

Totals in `ipl_auction`: **`1,917`** auction player entries (`1,644 SOLD`, `273 UNSOLD`, `0 WITHDRAWN`).

| Year | Mode | Registered | Sold | Unsold | Currency / INR Pricing | Completeness Status |
|---|---|---|---|---|---|---|
| 2008 | Vintage | 103 | 89 | 14 | USD auction (`*_inr = NULL`) | `PARTIAL_SOLD_AND_UNSOLD` |
| 2009 | Vintage | 17 | 17 | 0 | USD auction (`*_inr = NULL`) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2010 | Vintage | 11 | 11 | 0 | USD auction (`*_inr = NULL`) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2011 | Vintage | 127 | 127 | 0 | USD auction (`*_inr = NULL`) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2012 | Vintage | 25 | 25 | 0 | USD auction (`*_inr = NULL`) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2013 | Vintage | 37 | 37 | 0 | USD auction (`*_inr = NULL`) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2014 | Vintage | 151 | 151 | 0 | INR Lakhs (`base` + `final` populated) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2015 | Vintage | 66 | 66 | 0 | INR Lakhs (`base` + `final` populated) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2016 | Vintage | 94 | 94 | 0 | INR Lakhs (`base` + `final` populated) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2017 | Vintage | 66 | 66 | 0 | INR Lakhs (`base` + `final` populated) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2018 | Fiery | 169 | 169 | 0 | INR Lakhs (`base` + `final` populated) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2019 | Fiery | 60 | 60 | 0 | INR Lakhs (`base` + `final` populated) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2020 | Fiery | 62 | 62 | 0 | INR Lakhs (`base` + `final` populated) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2021 | Fiery | 57 | 57 | 0 | INR Lakhs (`base` + `final` populated) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2022 | Fiery | 204 | 204 | 0 | INR Lakhs (`base` + `final` populated) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2023 | Fiery | 80 | 80 | 0 | INR Lakhs (`base` + `final` populated) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2024 | Fiery | 331 | 72 | 259 | INR (`base` on unsold, `final` on sold) | `PARTIAL_SOLD_AND_UNSOLD` (MIT preserved) |
| 2025 | Fiery | 180 | 180 | 0 | INR Lakhs (`179 base`, `180 final`) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2026 | Fiery | 77 | 77 | 0 | INR Lakhs (`base` + `final` populated) | `PARTIAL_SOLD_ONLY` (unsold pool missing) |
| 2027 | Fiery | 0 | 0 | 0 | Provisional (no registrations invented) | `PROVISIONAL_YEAR` |

## 3. Data Integrity & Missing-Pool Honesty
- Unsold player lists for `2009`–`2023` and `2025`–`2026` (and additional 2008 unsold shortlists beyond the 14 listed on Wikipedia) are **explicitly reported as missing** via `GET /api/v1/auction-completeness` (`years_missing_full_unsold_pool`).
- 2008–2013 auctions were held in USD; `base_price_inr` and `final_price_inr` are left `NULL` rather than fabricating historical exchange rates.
- Match appearances (Cricsheet ODC-By) remain strictly separated from auction registrations.
