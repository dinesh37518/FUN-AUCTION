# Phase 2 & 2.5 Checklist

- [x] Verify Python dependency compatibility (`sqlalchemy`, `alembic`, `psycopg[binary]`, `pytest`, `httpx` on Python 3.15.2)
- [x] Implement pooled SQLAlchemy engine, session lifecycle, and `DeclarativeBase` (`backend/app/db/`)
- [x] Implement all 15 Phase 2 models plus Phase 2.5 `AuctionMode`, `AuctionModeFranchise`, and `source_id` attribution
- [x] Generate and verify Alembic migrations (`9aabef7a558a` and `f085a04cd9f7`)
- [x] Seed 2008–2026 historical seasons, provisional 2027, 17 historical franchises, and Vintage/Fiery modes with 10 simulation franchises each
- [x] Build reusable CSV/JSON/dict historical data ingestion framework with `DataSource` & `DataImportJob` provenance
- [x] Import ODC-By Cricsheet IPL archive (`1,243` matches, `1,105` canonical players) and deduplicated MIT 2024 auction entries (`331` registrations)
- [x] Implement all Phase 2 & Phase 2.5 `/api/v1` endpoints with strict mode year-range isolation, pagination, and filters
- [x] Integrate live Vintage/Fiery mode explorer into Next.js frontend while preserving the landing page
- [x] Rename `firey` mode to `fiery` (**Fiery Mode**) via reversible in-place Alembic migration (`86936f04e786`)
- [x] Import CC BY-SA 4.0 Wikipedia auction tables (`2008`–`2023`, `2025`–`2026`, `1,586` entries) while preserving `331` 2024 MIT records (`1,917` total entries)
- [x] Build year-by-year Data Completeness Dashboard API (`GET /api/v1/auction-completeness`) and UI panel
- [x] Phase 2.6.1 data-quality audit: add `transaction_type` + `original_currency` columns (`73f5168b52e9`), backfill all `1,917` entries idempotently, and enforce DB-level check preventing non-auction movements from being marked `SOLD`
- [ ] Review Phase 2.6.1 audit report before Phase 3 approval
