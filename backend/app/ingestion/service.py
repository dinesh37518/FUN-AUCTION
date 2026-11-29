from collections.abc import Iterable
from datetime import date, datetime, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ingestion.schemas import (
    AuctionEntryIngestRecord,
    DataSourceInput,
    ImportErrorItem,
    ImportJobReport,
    PlayerSeasonIngestRecord,
    PlayerSeasonStatsIngestRecord,
)
from app.models import (
    AuctionEvent,
    AuctionPlayerEntry,
    DataImportJob,
    DataSource,
    Franchise,
    Player,
    PlayerSeason,
    PlayerSeasonStatistics,
    PlayerTeamHistory,
    Season,
    SeasonFranchise,
)


class ReconciliationError(ValueError):
    """Raised when a record cannot be safely matched or validated."""


class HistoricalIngestionService:
    """Idempotent historical dataset importer with provenance tracking and validation."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_or_register_source(self, source_input: DataSourceInput) -> DataSource:
        """Create or update a DataSource attribution record."""
        source = self.db.scalar(
            select(DataSource).where(DataSource.source_name == source_input.source_name)
        )
        if source is None:
            source = DataSource(**source_input.model_dump())
            self.db.add(source)
            self.db.flush()
        else:
            source.source_url = source_input.source_url or source.source_url
            source.publisher = source_input.publisher or source.publisher
            source.license_information = (
                source_input.license_information or source.license_information
            )
            source.access_date = source_input.access_date or source.access_date
            source.reliability_status = source_input.reliability_status
        return source

    def _resolve_season(
        self,
        edition_code: str | None,
        season_year: int | None,
    ) -> Season:
        if edition_code:
            season = self.db.scalar(select(Season).where(Season.edition_code == edition_code))
            if season is None:
                raise ReconciliationError(f"Unknown season edition_code: {edition_code}")
            return season

        if season_year is not None:
            matches = self.db.scalars(select(Season).where(Season.year == season_year)).all()
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise ReconciliationError(
                    f"Multiple editions exist for year {season_year}; specify season_edition_code."
                )
            raise ReconciliationError(f"Unknown season year: {season_year}")

        raise ReconciliationError("Either season_edition_code or season_year is required.")

    def _resolve_franchise(
        self,
        franchise_code: str,
        season: Season | None = None,
        require_season_participation: bool = False,
    ) -> Franchise:
        franchise = self.db.scalar(
            select(Franchise).where(Franchise.code == franchise_code.upper())
        )
        if franchise is None:
            raise ReconciliationError(f"Unknown franchise code: {franchise_code}")

        if require_season_participation and season is not None:
            participates = self.db.scalar(
                select(SeasonFranchise).where(
                    SeasonFranchise.season_id == season.id,
                    SeasonFranchise.franchise_id == franchise.id,
                )
            )
            if participates is None:
                raise ReconciliationError(
                    f"Franchise {franchise.code} is not registered for {season.edition_code}."
                )
        return franchise

    def _reconcile_player(
        self,
        full_name: str,
        display_name: str | None,
        date_of_birth: date | None,
        nationality_code: str | None,
        primary_identity_reference: str | None,
    ) -> tuple[Player, bool]:
        """Find an existing canonical Player or create one without duplicating identities."""
        normalized_name = full_name.strip()
        if primary_identity_reference:
            by_ref = self.db.scalar(
                select(Player).where(
                    Player.primary_identity_reference == primary_identity_reference
                )
            )
            if by_ref is not None:
                return by_ref, False

        name_matches = self.db.scalars(
            select(Player).where(func.lower(Player.full_name) == normalized_name.lower())
        ).all()

        if date_of_birth is not None:
            dob_matches = [p for p in name_matches if p.date_of_birth == date_of_birth]
            if len(dob_matches) == 1:
                player = dob_matches[0]
                if primary_identity_reference and not player.primary_identity_reference:
                    player.primary_identity_reference = primary_identity_reference
                return player, False
            if len(dob_matches) > 1:
                raise ReconciliationError(
                    f"Ambiguous player match for {normalized_name} ({date_of_birth})."
                )

        if len(name_matches) == 1:
            candidate = name_matches[0]
            # Only merge when neither side conflicts on DOB or nationality.
            dob_conflict = (
                date_of_birth is not None
                and candidate.date_of_birth is not None
                and candidate.date_of_birth != date_of_birth
            )
            nat_conflict = (
                nationality_code is not None
                and candidate.nationality_code is not None
                and candidate.nationality_code.upper() != nationality_code.upper()
            )
            if not dob_conflict and not nat_conflict:
                if primary_identity_reference and not candidate.primary_identity_reference:
                    candidate.primary_identity_reference = primary_identity_reference
                if date_of_birth is not None and candidate.date_of_birth is None:
                    candidate.date_of_birth = date_of_birth
                if nationality_code is not None and candidate.nationality_code is None:
                    candidate.nationality_code = nationality_code.upper()
                return candidate, False
        elif len(name_matches) > 1:
            raise ReconciliationError(
                f"Multiple players named '{normalized_name}' exist; provide primary_identity_reference or date_of_birth."
            )

        player = Player(
            full_name=normalized_name,
            display_name=(display_name or normalized_name).strip(),
            date_of_birth=date_of_birth,
            nationality_code=nationality_code.upper() if nationality_code else None,
            primary_identity_reference=primary_identity_reference,
        )
        self.db.add(player)
        self.db.flush()
        return player, True

    def _start_job(
        self,
        source: DataSource,
        dataset_name: str,
        season: Season | None = None,
    ) -> DataImportJob:
        job = DataImportJob(
            source_id=source.id,
            dataset_name=dataset_name,
            season_id=season.id if season is not None else None,
            import_status="running",
            started_at=datetime.now(timezone.utc),
        )
        self.db.add(job)
        self.db.flush()
        return job

    def _finish_job(
        self,
        job: DataImportJob,
        processed: int,
        created: int,
        updated: int,
        errors: list[ImportErrorItem],
    ) -> ImportJobReport:
        job.records_processed = processed
        job.records_created = created
        job.records_updated = updated
        job.records_rejected = len(errors)
        job.error_summary = [err.model_dump() for err in errors]
        job.completed_at = datetime.now(timezone.utc)
        job.import_status = "completed_with_errors" if errors else "completed"
        self.db.commit()
        return ImportJobReport(
            job_id=job.id,
            source_id=job.source_id,
            dataset_name=job.dataset_name,
            import_status=job.import_status,
            records_processed=job.records_processed,
            records_created=job.records_created,
            records_updated=job.records_updated,
            records_rejected=job.records_rejected,
            errors=errors,
            started_at=job.started_at,
            completed_at=job.completed_at,
        )

    def import_player_seasons(
        self,
        records: Iterable[dict[str, Any]],
        source_input: DataSourceInput,
        dataset_name: str,
    ) -> ImportJobReport:
        """Validate and idempotently import Player + PlayerSeason + optional team history."""
        source = self.get_or_register_source(source_input)
        job = self._start_job(source=source, dataset_name=dataset_name)

        processed = created = updated = 0
        errors: list[ImportErrorItem] = []

        for idx, raw in enumerate(records, start=1):
            processed += 1
            try:
                with self.db.begin_nested():
                    record = PlayerSeasonIngestRecord.model_validate(raw)
                    season = self._resolve_season(record.season_edition_code, record.season_year)
                    franchise = (
                        self._resolve_franchise(
                            record.season_team_code,
                            season=season,
                            require_season_participation=True,
                        )
                        if record.season_team_code
                        else None
                    )
                    player, player_created = self._reconcile_player(
                        full_name=record.full_name,
                        display_name=record.display_name,
                        date_of_birth=record.date_of_birth,
                        nationality_code=record.nationality_code,
                        primary_identity_reference=record.primary_identity_reference,
                    )

                    ps = self.db.scalar(
                        select(PlayerSeason).where(
                            PlayerSeason.player_id == player.id,
                            PlayerSeason.season_id == season.id,
                        )
                    )
                    if ps is None:
                        ps = PlayerSeason(
                            player_id=player.id,
                            season_id=season.id,
                            role=record.role,
                            batting_style=record.batting_style,
                            bowling_style=record.bowling_style,
                            is_overseas=record.is_overseas,
                            is_capped=record.is_capped,
                            season_team_id=franchise.id if franchise else None,
                            eligibility_status=record.eligibility_status,
                            statistics_json=record.statistics_json,
                        )
                        self.db.add(ps)
                        self.db.flush()
                        created += 1
                    else:
                        ps.role = record.role if record.role != "unknown" else ps.role
                        ps.batting_style = record.batting_style or ps.batting_style
                        ps.bowling_style = record.bowling_style or ps.bowling_style
                        if record.is_overseas is not None:
                            ps.is_overseas = record.is_overseas
                        if record.is_capped is not None:
                            ps.is_capped = record.is_capped
                        if franchise is not None:
                            ps.season_team_id = franchise.id
                        if record.eligibility_status != "unknown":
                            ps.eligibility_status = record.eligibility_status
                        if record.statistics_json:
                            ps.statistics_json = {**ps.statistics_json, **record.statistics_json}
                        if not player_created:
                            updated += 1
                        else:
                            created += 1

                    if franchise is not None:
                        assoc = record.association_type or "squad_member"
                        existing_hist = self.db.scalar(
                            select(PlayerTeamHistory).where(
                                PlayerTeamHistory.player_id == player.id,
                                PlayerTeamHistory.season_id == season.id,
                                PlayerTeamHistory.franchise_id == franchise.id,
                                PlayerTeamHistory.association_type == assoc,
                            )
                        )
                        if existing_hist is None:
                            self.db.add(
                                PlayerTeamHistory(
                                    player_id=player.id,
                                    season_id=season.id,
                                    franchise_id=franchise.id,
                                    association_type=assoc,
                                    source_status=record.source_status,
                                )
                            )
            except (ValidationError, ReconciliationError, ValueError) as exc:
                errors.append(
                    ImportErrorItem(
                        row_number=idx,
                        reason=str(exc),
                        raw_identifier=str(raw.get("full_name", "")),
                    )
                )

        return self._finish_job(job, processed, created, updated, errors)

    def import_auction_entries(
        self,
        records: Iterable[dict[str, Any]],
        source_input: DataSourceInput,
        dataset_name: str,
    ) -> ImportJobReport:
        """Validate and idempotently import AuctionEvent + AuctionPlayerEntry records."""
        source = self.get_or_register_source(source_input)
        job = self._start_job(source=source, dataset_name=dataset_name)

        processed = created = updated = 0
        errors: list[ImportErrorItem] = []

        for idx, raw in enumerate(records, start=1):
            processed += 1
            try:
                with self.db.begin_nested():
                    record = AuctionEntryIngestRecord.model_validate(raw)
                    season = self._resolve_season(record.season_edition_code, record.season_year)
                    winning_franchise = (
                        self._resolve_franchise(
                            record.winning_franchise_code,
                            season=season,
                            require_season_participation=True,
                        )
                        if record.winning_franchise_code
                        else None
                    )
                    if record.auction_status == "SOLD" and winning_franchise is None:
                        raise ReconciliationError(
                            "SOLD auction entry requires a valid winning_franchise_code."
                        )

                    event = self.db.scalar(
                        select(AuctionEvent).where(
                            AuctionEvent.season_id == season.id,
                            AuctionEvent.event_name == record.event_name,
                        )
                    )
                    if event is None:
                        event = AuctionEvent(
                            season_id=season.id,
                            auction_year=season.year,
                            event_name=record.event_name,
                            event_type=record.event_type,
                            auction_date=record.auction_date,
                            location=record.location,
                            source_id=source.id,
                            source_status=record.source_status,
                        )
                        self.db.add(event)
                        self.db.flush()
                    elif event.source_id is None:
                        event.source_id = source.id

                    player, _ = self._reconcile_player(
                        full_name=record.full_name,
                        display_name=record.display_name,
                        date_of_birth=record.date_of_birth,
                        nationality_code=record.nationality_code,
                        primary_identity_reference=record.primary_identity_reference,
                    )

                    player_season = self.db.scalar(
                        select(PlayerSeason).where(
                            PlayerSeason.player_id == player.id,
                            PlayerSeason.season_id == season.id,
                        )
                    )

                    entry = self.db.scalar(
                        select(AuctionPlayerEntry).where(
                            AuctionPlayerEntry.auction_event_id == event.id,
                            AuctionPlayerEntry.player_id == player.id,
                        )
                    )
                    if entry is None:
                        entry = AuctionPlayerEntry(
                            auction_event_id=event.id,
                            player_id=player.id,
                            player_season_id=player_season.id if player_season else None,
                            registration_number=record.registration_number,
                            player_category=record.player_category,
                            base_price_inr=record.base_price_inr,
                            auction_status=record.auction_status,
                            final_price_inr=record.final_price_inr,
                            winning_franchise_id=(
                                winning_franchise.id if winning_franchise else None
                            ),
                            sequence_number=record.sequence_number,
                            transaction_type=record.transaction_type,
                            original_currency=record.original_currency,
                            original_price_unit=record.original_price_unit,
                            original_base_price=record.original_base_price,
                            original_final_price=record.original_final_price,
                            source_id=source.id,
                            source_status=record.source_status,
                        )
                        self.db.add(entry)
                        self.db.flush()
                        created += 1
                    else:
                        entry.player_season_id = (
                            player_season.id if player_season else entry.player_season_id
                        )
                        entry.registration_number = (
                            record.registration_number or entry.registration_number
                        )
                        entry.player_category = record.player_category or entry.player_category
                        if record.base_price_inr is not None:
                            entry.base_price_inr = record.base_price_inr
                        entry.auction_status = record.auction_status
                        if record.final_price_inr is not None:
                            entry.final_price_inr = record.final_price_inr
                        if winning_franchise is not None:
                            entry.winning_franchise_id = winning_franchise.id
                        if record.sequence_number is not None:
                            entry.sequence_number = record.sequence_number
                        entry.transaction_type = record.transaction_type
                        if record.original_currency is not None:
                            entry.original_currency = record.original_currency
                        if record.original_price_unit is not None:
                            entry.original_price_unit = record.original_price_unit
                        if record.original_base_price is not None:
                            entry.original_base_price = record.original_base_price
                        if record.original_final_price is not None:
                            entry.original_final_price = record.original_final_price
                        entry.source_id = source.id
                        entry.source_status = record.source_status
                        updated += 1

                    if record.auction_status == "SOLD" and winning_franchise is not None:
                        existing_hist = self.db.scalar(
                            select(PlayerTeamHistory).where(
                                PlayerTeamHistory.player_id == player.id,
                                PlayerTeamHistory.season_id == season.id,
                                PlayerTeamHistory.franchise_id == winning_franchise.id,
                                PlayerTeamHistory.association_type == "auction_bought",
                            )
                        )
                        if existing_hist is None:
                            self.db.add(
                                PlayerTeamHistory(
                                    player_id=player.id,
                                    season_id=season.id,
                                    franchise_id=winning_franchise.id,
                                    association_type="auction_bought",
                                    source_status=record.source_status,
                                )
                            )
            except (ValidationError, ReconciliationError, ValueError) as exc:
                errors.append(
                    ImportErrorItem(
                        row_number=idx,
                        reason=str(exc),
                        raw_identifier=str(raw.get("full_name", "")),
                    )
                )

        return self._finish_job(job, processed, created, updated, errors)

    def import_player_season_statistics(
        self,
        records: Iterable[dict[str, Any]],
        source_input: DataSourceInput,
        dataset_name: str,
    ) -> ImportJobReport:
        """Validate and idempotently import PlayerSeasonStatistics without inventing nulls."""
        source = self.get_or_register_source(source_input)
        job = self._start_job(source=source, dataset_name=dataset_name)

        processed = created = updated = 0
        errors: list[ImportErrorItem] = []

        for idx, raw in enumerate(records, start=1):
            processed += 1
            try:
                with self.db.begin_nested():
                    record = PlayerSeasonStatsIngestRecord.model_validate(raw)
                    season = self._resolve_season(record.season_edition_code, record.season_year)
                    player, _ = self._reconcile_player(
                        full_name=record.full_name,
                        display_name=None,
                        date_of_birth=record.date_of_birth,
                        nationality_code=record.nationality_code,
                        primary_identity_reference=record.primary_identity_reference,
                    )
                    stats = self.db.scalar(
                        select(PlayerSeasonStatistics).where(
                            PlayerSeasonStatistics.player_id == player.id,
                            PlayerSeasonStatistics.season_id == season.id,
                        )
                    )
                    fields = {
                        "matches_played": record.matches_played,
                        "innings": record.innings,
                        "runs": record.runs,
                        "batting_average": record.batting_average,
                        "strike_rate": record.strike_rate,
                        "fifties": record.fifties,
                        "hundreds": record.hundreds,
                        "wickets": record.wickets,
                        "bowling_average": record.bowling_average,
                        "economy_rate": record.economy_rate,
                        "best_bowling_figures": record.best_bowling_figures,
                        "catches": record.catches,
                        "source_status": record.source_status,
                    }
                    if stats is None:
                        stats = PlayerSeasonStatistics(
                            player_id=player.id,
                            season_id=season.id,
                            **fields,
                        )
                        self.db.add(stats)
                        self.db.flush()
                        created += 1
                    else:
                        for key, val in fields.items():
                            if val is not None:
                                setattr(stats, key, val)
                        updated += 1
            except (ValidationError, ReconciliationError, ValueError) as exc:
                errors.append(
                    ImportErrorItem(
                        row_number=idx,
                        reason=str(exc),
                        raw_identifier=str(raw.get("full_name", "")),
                    )
                )

        return self._finish_job(job, processed, created, updated, errors)
