from datetime import date, datetime
from decimal import Decimal
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DatabaseHealthRead(BaseModel):
    status: str
    database: str


class EraRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    description: str | None
    status: str
    created_at: datetime
    updated_at: datetime


class FranchiseSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    short_name: str
    is_custom: bool
    status: str


class FranchiseRead(FranchiseSummary):
    description: str | None
    created_at: datetime
    updated_at: datetime


class SeasonRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    era_id: uuid.UUID
    year: int
    edition_code: str
    display_name: str
    status: str
    data_status: str
    created_at: datetime
    updated_at: datetime


class SeasonDetail(SeasonRead):
    era: EraRead
    franchise_count: int


class SeasonFranchiseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    season_id: uuid.UUID
    franchise_id: uuid.UUID
    participation_type: str
    is_historical: bool
    display_order: int
    franchise: FranchiseSummary


class PlayerRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    display_name: str
    date_of_birth: date | None
    nationality_code: str | None
    primary_identity_reference: str | None
    created_at: datetime
    updated_at: datetime


class PlayerSeasonRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    player_id: uuid.UUID
    season_id: uuid.UUID
    role: str
    batting_style: str | None
    bowling_style: str | None
    is_overseas: bool | None
    is_capped: bool | None
    season_team_id: uuid.UUID | None
    eligibility_status: str
    statistics_json: dict[str, Any]
    player: PlayerRead
    season_team: FranchiseSummary | None


class PlayerDetail(PlayerRead):
    seasons: list[PlayerSeasonRead]


class AuctionEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    season_id: uuid.UUID
    auction_year: int
    event_name: str
    event_type: str
    auction_date: date | None
    location: str | None
    source_status: str
    created_at: datetime
    updated_at: datetime


class AuctionPlayerEntryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    auction_event_id: uuid.UUID
    player_id: uuid.UUID
    player_season_id: uuid.UUID | None
    registration_number: str | None
    player_category: str | None
    base_price_inr: int | None
    auction_status: str
    final_price_inr: int | None
    winning_franchise_id: uuid.UUID | None
    sequence_number: int | None
    transaction_type: str
    original_currency: str | None = None
    original_price_unit: str | None = None
    original_base_price: Decimal | None = None
    original_final_price: Decimal | None = None
    source_status: str
    player: PlayerRead
    winning_franchise: FranchiseSummary | None


class PlayerTeamHistoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    player_id: uuid.UUID
    season_id: uuid.UUID
    franchise_id: uuid.UUID
    association_type: str
    valid_from: date | None
    valid_until: date | None
    source_status: str
    franchise: FranchiseSummary


class PlayerSeasonStatisticsRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    player_id: uuid.UUID
    season_id: uuid.UUID
    matches_played: int | None
    innings: int | None
    runs: int | None
    batting_average: Decimal | None
    strike_rate: Decimal | None
    fifties: int | None
    hundreds: int | None
    wickets: int | None
    bowling_average: Decimal | None
    economy_rate: Decimal | None
    best_bowling_figures: str | None
    catches: int | None
    source_status: str


class PlayerMatchStatisticsRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    match_id: uuid.UUID
    player_id: uuid.UUID
    franchise_id: uuid.UUID | None
    runs: int | None
    balls_faced: int | None
    fours: int | None
    sixes: int | None
    wickets: int | None
    overs_bowled: Decimal | None
    runs_conceded: int | None
    catches: int | None
    run_outs: int | None
    statistics_json: dict[str, Any]
    source_status: str


class PlayerStatisticsResponse(BaseModel):
    player_id: uuid.UUID
    season_statistics: list[PlayerSeasonStatisticsRead]
    match_statistics: list[PlayerMatchStatisticsRead]


class RetentionSlabInput(BaseModel):
    slot_order: int
    player_category: str = "any"
    deduction_inr: int
    min_priority: int = 1


class RetentionSlabRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slot_order: int
    player_category: str
    deduction_inr: int
    min_priority: int


class RuleProfileCreate(BaseModel):
    season_id: uuid.UUID
    mode_code: str | None = None
    name: str
    is_simulation_preset: bool = True
    purse_cap_inr: int
    min_squad_size: int = 18
    max_squad_size: int = 25
    max_overseas_players: int = 8
    playing_xi_size: int = 11
    max_overseas_in_xi: int = 4
    max_retentions: int = 5
    max_capped_retentions: int | None = None
    max_uncapped_retentions: int | None = None
    max_overseas_retentions: int | None = None
    max_rtm_cards: int = 1
    rtm_enabled: bool = True
    status: str = "draft"
    source_status: str = "UNVERIFIED"
    config_json: dict[str, Any] = {}
    slabs: list[RetentionSlabInput] = []


class RuleProfileRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    season_id: uuid.UUID
    mode_id: uuid.UUID | None = None
    version: int
    name: str
    is_simulation_preset: bool
    purse_cap_inr: int
    min_squad_size: int
    max_squad_size: int
    max_overseas_players: int
    playing_xi_size: int
    max_overseas_in_xi: int
    max_retentions: int
    max_capped_retentions: int | None
    max_uncapped_retentions: int | None
    max_overseas_retentions: int | None
    max_rtm_cards: int
    rtm_enabled: bool
    config_json: dict[str, Any]
    status: str
    source_status: str
    published_at: datetime | None
    retention_slabs: list[RetentionSlabRead] = []
    created_at: datetime
    updated_at: datetime


class SimulationRoomCreate(BaseModel):
    room_code: str
    name: str
    mode_code: str
    rule_profile_id: uuid.UUID
    is_private: bool = False
    strict_completion_checks: bool = True
    cancellation_policy: str = "settle_executed_withdraw_pending"
    allow_provisional_rules: bool = False
    timer_duration_seconds: int = 30
    bid_reset_seconds: int = 10
    bid_increment_config: dict[str, Any] | None = None
    franchise_assignments: dict[str, str] | None = None
    scoring_profile_name: str | None = None
    scoring_profile_version: int | None = None


class RetentionChoiceCreate(BaseModel):
    franchise_code: str
    player_id: uuid.UUID
    slot_order: int
    retention_priority: int = 1
    player_category: str = "any"
    is_overseas: bool = False
    custom_deduction_inr: int | None = None
    idempotency_key: str | None = None
    notes: str | None = None


class RetentionChoiceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    room_config_id: uuid.UUID
    franchise_state_id: uuid.UUID
    rule_profile_id: uuid.UUID
    player_id: uuid.UUID
    slot_order: int
    retention_priority: int
    player_category: str
    is_overseas: bool
    deduction_inr: int
    source_status: str
    notes: str | None
    player: PlayerRead | None = None


class SimulationFranchiseStateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    franchise_id: uuid.UUID
    initial_purse_inr: int
    remaining_purse_inr: int
    retentions_used: int
    squad_size: int
    overseas_count: int
    rtm_cards_remaining: int
    franchise: FranchiseSummary
    retention_choices: list[RetentionChoiceRead] = []


class SimulationRoomRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    room_code: str
    name: str
    mode_id: uuid.UUID
    rule_profile_id: uuid.UUID
    scoring_profile_id: uuid.UUID | None = None
    status: str
    is_private: bool
    strict_completion_checks: bool
    cancellation_policy: str
    allow_provisional_rules: bool
    retentions_locked: bool
    retentions_locked_at: datetime | None = None
    rule_locked_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    cancelled_at: datetime | None = None
    timer_duration_seconds: int
    bid_reset_seconds: int
    bid_increment_config: dict[str, Any] | None = None
    mode: AuctionModeRead | None = None
    rule_profile: RuleProfileRead
    franchise_states: list[SimulationFranchiseStateRead] = []
    created_at: datetime


class PurseLedgerEntryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    room_config_id: uuid.UUID
    franchise_state_id: uuid.UUID
    entry_type: str
    amount_inr: int
    balance_after_inr: int
    reference_id: uuid.UUID | None
    description: str
    idempotency_key: str
    created_at: datetime


class EligibilityValidationRequest(BaseModel):
    player_id: uuid.UUID | None = None
    franchise_code: str | None = None
    check_rtm: bool = False
    current_squad_count: int = 0
    current_overseas_count: int = 0
    is_overseas: bool = False
    bid_amount_inr: int = 0
    squad_player_ids: list[uuid.UUID] | None = None
    overseas_player_ids: list[uuid.UUID] = []
    playing_xi_ids: list[uuid.UUID] | None = None


class EligibilityValidationResponse(BaseModel):
    eligible: bool
    reasons: list[str]


class SeasonRulesResponse(BaseModel):
    season_id: uuid.UUID
    edition_code: str
    season_status: str
    rule_profiles: list[RuleProfileRead]
    note: str | None = None


class AuctionModeFranchiseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    display_order: int
    is_active: bool
    franchise: FranchiseSummary


class ModeYearCompleteness(BaseModel):
    year: int
    edition_code: str
    season_status: str
    data_status: str
    auction_entries_count: int
    match_players_count: int


class AuctionModeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    display_name: str
    description: str | None
    pool_start_year: int
    pool_end_year: int
    eligibility_rule: str
    includes_provisional_2027: bool
    status: str
    franchise_count: int = 10


class AuctionModeDetail(AuctionModeRead):
    franchises: list[AuctionModeFranchiseRead]
    year_completeness: list[ModeYearCompleteness]
    total_auction_entries: int
    verified_entries: int
    partially_verified_entries: int
    unverified_entries: int


class ModePlayerPoolItem(BaseModel):
    entry_id: uuid.UUID
    auction_event_id: uuid.UUID
    auction_year: int
    event_name: str
    event_type: str
    player: PlayerRead
    role: str | None
    auction_status: str
    base_price_inr: int | None
    final_price_inr: int | None
    transaction_type: str
    original_currency: str | None = None
    original_price_unit: str | None = None
    original_base_price: Decimal | None = None
    original_final_price: Decimal | None = None
    historical_winning_franchise: FranchiseSummary | None
    source_status: str
    source_name: str | None


class ModePlayerFiltersResponse(BaseModel):
    mode_code: str
    pool_start_year: int
    pool_end_year: int
    configured_years: list[int]
    available_auction_years: list[int]
    auction_statuses: list[str]
    nationalities: list[str]
    roles: list[str]
    historical_winning_franchises: list[FranchiseSummary]
    min_base_price_inr: int | None
    max_base_price_inr: int | None
    total_entries: int
    verified_entries: int
    partially_verified_entries: int
    unverified_entries: int
    missing_years: list[int]
    has_provisional_2027: bool


class PlayerAuctionHistoryItem(BaseModel):
    entry_id: uuid.UUID
    auction_event_id: uuid.UUID
    season_id: uuid.UUID
    auction_year: int
    event_name: str
    event_type: str
    auction_date: date | None
    registration_number: str | None
    player_category: str | None
    base_price_inr: int | None
    auction_status: str
    final_price_inr: int | None
    historical_winning_franchise: FranchiseSummary | None
    source_status: str
    source_name: str | None
    eligible_modes: list[str]


class PlayerAuctionHistoryResponse(BaseModel):
    player: PlayerRead
    total_registrations: int
    items: list[PlayerAuctionHistoryItem]


class DataSourceSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_name: str
    source_url: str | None
    publisher: str | None
    license_information: str | None
    access_date: date | None
    reliability_status: str


class YearAuctionCompletenessItem(BaseModel):
    year: int
    edition_code: str
    mode_code: str
    season_status: str
    data_status: str
    registered_players: int
    sold_count: int
    unsold_count: int
    withdrawn_count: int
    not_sold_count: int
    unknown_count: int
    verified_count: int
    partially_verified_count: int
    unverified_count: int
    confirmed_auction_purchases: int
    rtm_purchases: int
    non_auction_movements: int
    inr_entries: int
    usd_entries: int
    missing_data_status: str
    sources: list[DataSourceSummary]


class AuctionCompletenessReportResponse(BaseModel):
    total_years: int
    total_registered_players: int
    total_sold: int
    total_unsold: int
    total_withdrawn: int
    total_confirmed_auction_purchases: int
    total_rtm_purchases: int
    total_non_auction_movements: int
    total_inr_entries: int
    total_usd_entries: int
    total_verified: int
    total_partially_verified: int
    total_unverified: int
    years_with_auction_data: list[int]
    years_missing_full_unsold_pool: list[int]
    provisional_years: list[int]
    all_sources: list[DataSourceSummary]
    years: list[YearAuctionCompletenessItem]


class RoomTransitionRequest(BaseModel):
    target_state: str
    reason: str = ""


class CustomPoolPlayerInput(BaseModel):
    player_id: uuid.UUID
    base_price_inr: int = 2_000_000
    is_overseas: bool | None = None
    player_role: str | None = None


class GenerateLotsRequest(BaseModel):
    include_mode_pool: bool = True
    auction_years: list[int] | None = None
    player_ids: list[uuid.UUID] | None = None
    custom_players: list[CustomPoolPlayerInput] = []
    default_base_price_inr: int = 2_000_000
    limit: int | None = None
    idempotency_key: str | None = None


class BidCreateRequest(BaseModel):
    franchise_code: str
    bid_amount_inr: int
    idempotency_key: str


class FinalizeLotRequest(BaseModel):
    outcome: str
    reason: str = ""


class RecoverLotRequest(BaseModel):
    action: str
    reason: str


class RoomMemberCreateRequest(BaseModel):
    user_id: str
    member_role: str = "participant"
    franchise_code: str | None = None


class RoomMemberRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    room_config_id: uuid.UUID
    user_id: str
    member_role: str
    franchise_id: uuid.UUID | None
    franchise: FranchiseSummary | None = None
    created_at: datetime


class SimulationAuctionLotRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    room_config_id: uuid.UUID
    player_id: uuid.UUID
    source_auction_entry_id: uuid.UUID | None
    pool_origin: str
    historical_base_price_verified: bool = False
    provenance_label: str = "custom_simulation"
    is_overseas: bool
    player_role: str | None
    sequence_number: int
    base_price_inr: int
    current_highest_bid_inr: int | None
    current_highest_franchise_id: uuid.UUID | None
    lot_status: str
    bid_count: int
    sold_price_inr: int | None
    winning_franchise_id: uuid.UUID | None
    opened_at: datetime | None
    timer_deadline_at: datetime | None
    paused_remaining_ms: int | None
    closed_at: datetime | None
    player: PlayerRead | None = None
    current_highest_franchise: FranchiseSummary | None = None
    winning_franchise: FranchiseSummary | None = None
    min_next_bid_inr: int | None = None


class SimulationBidRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    room_config_id: uuid.UUID
    lot_id: uuid.UUID
    franchise_id: uuid.UUID
    franchise_state_id: uuid.UUID
    bid_amount_inr: int
    sequence_in_lot: int | None
    bid_status: str
    rejection_reason: str | None
    idempotency_key: str
    created_at: datetime
    franchise: FranchiseSummary | None = None


class SimulationRoomEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    room_config_id: uuid.UUID
    sequence_number: int
    event_type: str
    from_state: str | None
    to_state: str | None
    actor_role: str
    reason: str
    metadata_json: dict[str, Any]
    created_at: datetime


class FranchisePurseSquadSummaryRead(BaseModel):
    franchise: FranchiseSummary
    initial_purse_inr: int
    remaining_purse_inr: int
    spent_inr: int
    ledger_sum_inr: int
    ledger_reconciled: bool
    retentions_used: int
    squad_size: int
    overseas_count: int
    rtm_cards_remaining: int
    acquired_lots: list[SimulationAuctionLotRead] = []
    retained_players: list[RetentionChoiceRead] = []


class SimulationRoomFranchisesSummaryResponse(BaseModel):
    room_id: uuid.UUID
    room_code: str
    room_status: str
    all_ledgers_reconciled: bool
    franchises: list[FranchisePurseSquadSummaryRead]


class RealtimePresenceItem(BaseModel):
    user_id: str
    member_role: str
    franchise_code: str | None = None
    connection_count: int = 1
    connected_at: datetime


class RoomSnapshotResponse(BaseModel):
    room: SimulationRoomRead
    active_lot: SimulationAuctionLotRead | None = None
    active_lot_bids: list[SimulationBidRead] = []
    franchises: list[FranchisePurseSquadSummaryRead] = []
    latest_sequence: int
    missed_events: list[SimulationRoomEventRead] = []
    snapshot_required: bool = True
    server_timestamp: datetime
    presence: list[RealtimePresenceItem] = []


class RoomSyncStatusResponse(BaseModel):
    room_id: uuid.UUID
    room_status: str
    retentions_locked: bool
    latest_sequence: int
    missed_events: list[SimulationRoomEventRead] = []
    snapshot_required: bool = False
    server_timestamp: datetime


class SquadPlayerHistorySummary(BaseModel):
    total_historical_appearances: int = 0
    historical_franchises: list[str] = []
    auction_year: int | None = None
    event_name: str | None = None
    transaction_type: str | None = None
    original_currency: str | None = None
    original_price_unit: str | None = None
    original_base_price: Decimal | None = None
    original_final_price: Decimal | None = None
    source_status: str | None = None
    source_name: str | None = None


class SquadPlayerItem(BaseModel):
    player_id: uuid.UUID
    full_name: str
    display_name: str
    nationality_code: str | None = None
    image_url: str | None = None
    role: str | None = None
    role_display: str
    acquisition_type: str
    acquisition_source_id: uuid.UUID
    slot_order: int | None = None
    lot_sequence_number: int | None = None
    acquisition_price_inr: int
    base_price_inr: int | None = None
    is_overseas: bool | None = None
    is_overseas_in_room: bool = False
    is_capped: bool | None = None
    pool_origin: str | None = None
    attributes_verified: bool = True
    verification_warnings: list[str] = []
    simulation_franchise_code: str
    simulation_franchise_name: str
    historical_context: SquadPlayerHistorySummary


class SquadCompositionCounts(BaseModel):
    wicketkeepers: int = 0
    batters: int = 0
    all_rounders: int = 0
    bowlers: int = 0
    unknown_unclassified: int = 0
    total_players: int = 0
    retained_count: int = 0
    auction_purchased_count: int = 0
    rtm_purchased_count: int = 0
    overseas_count: int = 0
    domestic_count: int = 0
    unverified_nationality_count: int = 0
    unverified_role_count: int = 0


class FranchisePurseSummaryResponse(BaseModel):
    room_id: uuid.UUID
    room_code: str
    franchise: FranchiseSummary
    initial_purse_inr: int
    retention_deductions_inr: int
    auction_spending_inr: int
    refunds_inr: int
    adjustments_inr: int
    total_spent_inr: int
    remaining_purse_inr: int
    ledger_sum_inr: int
    ledger_reconciled: bool
    spending_percentage: Decimal
    rtm_cards_remaining: int


class PurseTransactionItem(BaseModel):
    id: uuid.UUID
    entry_type: str
    category_label: str
    player_id: uuid.UUID | None = None
    player_name: str | None = None
    amount_inr: int
    balance_after_inr: int
    reference_id: uuid.UUID | None = None
    description: str
    idempotency_key: str
    transaction_status: str = "COMMITTED"
    created_at: datetime


class FranchisePurseTransactionsResponse(BaseModel):
    purse: FranchisePurseSummaryResponse
    total_transactions: int
    transactions: list[PurseTransactionItem]


class FranchiseSquadValidationResult(BaseModel):
    valid: bool
    errors: list[str] = []
    warnings: list[str] = []
    squad_size: int
    min_squad_size: int = 0
    max_squad_size: int = 0
    overseas_count: int
    max_overseas_players: int = 0
    playing_xi_size: int = 11
    max_overseas_in_xi: int = 4
    domestic_count: int
    unverified_nationality_count: int = 0
    unverified_role_count: int = 0
    remaining_purse: int
    ledger_reconciled: bool
    duplicate_player_ids: list[uuid.UUID] = []
    rule_profile_id: uuid.UUID
    rule_profile_name: str
    rule_profile_version: int
    rule_profile_status: str


class FranchiseSquadSummaryResponse(BaseModel):
    room_id: uuid.UUID
    room_code: str
    room_status: str
    mode_code: str
    mode_display_name: str
    rule_profile_id: uuid.UUID
    rule_profile_name: str
    rule_profile_version: int
    rule_profile_status: str
    franchise: FranchiseSummary
    composition: SquadCompositionCounts
    purse_summary: FranchisePurseSummaryResponse
    validation: FranchiseSquadValidationResult


class FranchiseSquadResponse(BaseModel):
    summary: FranchiseSquadSummaryResponse
    total_matching: int
    players: list[SquadPlayerItem]


class DataQualitySummary(BaseModel):
    verified_records: int = 0
    partially_verified_records: int = 0
    unverified_or_missing_records: int = 0
    unverified_nationality_count: int = 0
    unverified_role_count: int = 0
    notes: list[str] = []


class FranchiseSquadReportResponse(BaseModel):
    report_type: str = "franchise_squad_report"
    generated_at: datetime
    report_provenance: str
    financial_status: str = "RECONCILED"
    room_id: uuid.UUID
    room_code: str
    room_name: str
    room_status: str
    mode_code: str
    mode_display_name: str
    season_year: int | None = None
    rule_profile_id: uuid.UUID
    rule_profile_name: str
    rule_profile_version: int
    rule_profile_status: str
    franchise: FranchiseSummary
    summary: FranchiseSquadSummaryResponse
    retained_players: list[SquadPlayerItem] = []
    direct_auction_purchases: list[SquadPlayerItem] = []
    rtm_purchases: list[SquadPlayerItem] = []
    players: list[SquadPlayerItem] = []
    validation: FranchiseSquadValidationResult
    data_quality: DataQualitySummary


class FranchisePurseReportResponse(BaseModel):
    report_type: str = "franchise_purse_report"
    generated_at: datetime
    report_provenance: str
    financial_status: str = "RECONCILED"
    reconciliation_warning: str | None = None
    room_id: uuid.UUID
    room_code: str
    room_name: str
    room_status: str
    mode_code: str
    mode_display_name: str
    season_year: int | None = None
    rule_profile_id: uuid.UUID
    rule_profile_name: str
    rule_profile_version: int
    rule_profile_status: str
    purse: FranchisePurseSummaryResponse
    transaction_count: int
    transactions: list[PurseTransactionItem] = []
    data_quality: DataQualitySummary


class AuctionReportFranchiseRow(BaseModel):
    franchise: FranchiseSummary
    initial_purse_inr: int
    remaining_purse_inr: int
    retention_deductions_inr: int
    auction_spending_inr: int
    refunds_inr: int
    adjustments_inr: int
    total_spent_inr: int
    spending_percentage: Decimal
    ledger_reconciled: bool
    squad_size: int
    retained_count: int
    auction_purchased_count: int
    rtm_purchased_count: int
    overseas_count: int
    domestic_count: int
    unverified_nationality_count: int
    rtm_cards_remaining: int


class AuctionReportSoldPlayerRow(BaseModel):
    lot_id: uuid.UUID
    sequence_number: int
    player_id: uuid.UUID
    full_name: str
    nationality_code: str | None = None
    is_overseas: bool | None = None
    role: str | None = None
    role_display: str
    acquisition_type: str
    winning_franchise: FranchiseSummary
    base_price_inr: int
    sold_price_inr: int
    bid_count: int
    accepted_bid_count: int
    pool_origin: str
    source_status: str | None = None
    attributes_verified: bool


class AuctionReportLotRow(BaseModel):
    lot_id: uuid.UUID
    sequence_number: int
    player_id: uuid.UUID
    full_name: str
    nationality_code: str | None = None
    is_overseas: bool | None = None
    role: str | None = None
    role_display: str
    lot_status: str
    acquisition_type: str | None = None
    winning_franchise_code: str | None = None
    winning_franchise_name: str | None = None
    base_price_inr: int
    sold_price_inr: int | None = None
    accepted_bid_count: int
    pool_origin: str
    source_status: str | None = None
    attributes_verified: bool


class AuctionActivitySummary(BaseModel):
    total_lots_generated: int = 0
    sold_lots: int = 0
    unsold_lots: int = 0
    withdrawn_lots: int = 0
    pending_lots: int = 0
    open_or_paused_lots: int = 0
    total_bid_attempts: int = 0
    accepted_bids: int = 0
    rejected_bids: int = 0
    total_completed_auction_spend_inr: int = 0
    highest_sold_lot_price_inr: int | None = None
    highest_sold_player_name: str | None = None
    recent_events_count: int = 0


class AuctionWideReportResponse(BaseModel):
    report_type: str = "auction_wide_report"
    generated_at: datetime
    report_provenance: str
    financial_status: str = "RECONCILED"
    reconciliation_warning: str | None = None
    room_id: uuid.UUID
    room_code: str
    room_name: str
    room_status: str
    is_private: bool
    strict_completion_checks: bool
    retentions_locked: bool
    mode_code: str
    mode_display_name: str
    season_year: int | None = None
    rule_profile_id: uuid.UUID
    rule_profile_name: str
    rule_profile_version: int
    rule_profile_status: str
    min_squad_size: int
    max_squad_size: int
    max_overseas_players: int
    activity: AuctionActivitySummary
    participating_franchises: list[AuctionReportFranchiseRow] = []
    sold_players: list[AuctionReportSoldPlayerRow] = []
    all_lots: list[AuctionReportLotRow] = []
    data_quality: DataQualitySummary


# ── Phase 6.6: Auction Performance Analysis, Deterministic Ranking & Gemini AI ─────────


class GeminiFranchiseAnalysisOutput(BaseModel):
    """Strict qualitative structured narrative produced by Gemini without altering scores."""

    model_config = ConfigDict(extra="forbid")

    overall_assessment: str = Field(min_length=10, max_length=1200)
    key_strengths: list[str] = Field(min_length=1, max_length=6)
    key_weaknesses: list[str] = Field(min_length=1, max_length=6)
    batting_assessment: str = Field(min_length=10, max_length=800)
    bowling_assessment: str = Field(min_length=10, max_length=800)
    squad_balance_assessment: str = Field(min_length=10, max_length=800)
    auction_strategy_assessment: str = Field(min_length=10, max_length=800)
    purse_utilization_assessment: str = Field(min_length=10, max_length=800)
    improvement_recommendations: list[str] = Field(min_length=1, max_length=6)
    ranking_explanation: str = Field(min_length=10, max_length=800)


class CategoryScoreBreakdownRead(BaseModel):
    key: str
    label: str
    score: Decimal
    max_weight: int
    coverage_ratio: Decimal
    confidence: str
    notes: list[str] = []


class DataCoverageSummaryRead(BaseModel):
    total_players: int
    verified_roles_count: int
    verified_nationalities_count: int
    players_with_season_stats_count: int
    role_coverage_pct: Decimal
    nationality_coverage_pct: Decimal
    stats_coverage_pct: Decimal
    overall_coverage_pct: Decimal = Decimal("0.00")
    confidence_tier: str = "LIMITED"
    evidence_sufficient: bool = False
    limitations: list[str] = []


class AnalysisLeaderboardEntryRead(BaseModel):
    final_rank: int
    is_tied: bool
    franchise: FranchiseSummary
    deterministic_score: Decimal
    rule_compliant: bool
    squad_size: int
    overseas_count: int
    retained_count: int
    auction_purchased_count: int
    rtm_purchased_count: int
    remaining_purse_inr: int
    total_spent_inr: int
    category_scores: dict[str, CategoryScoreBreakdownRead]
    data_coverage: DataCoverageSummaryRead
    ai_status: str
    ai_model: str | None = None
    ai_error: str | None = None
    ai_analysis: GeminiFranchiseAnalysisOutput | None = None


class AuctionAnalysisRunRead(BaseModel):
    id: uuid.UUID
    room_id: uuid.UUID
    room_code: str
    room_status: str
    scoring_profile_version: int
    scoring_profile_name: str
    scoring_weights: dict[str, int]
    analysis_version: int
    status: str
    ai_overall_status: str
    tie_breaker_policy: str
    triggered_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    failure_reason: str | None = None


class AuctionAnalysisLeaderboardResponse(BaseModel):
    analysis_available: bool
    run: AuctionAnalysisRunRead | None = None
    leaderboard: list[AnalysisLeaderboardEntryRead] = []
    notice: str | None = None


class AuctionCompleteAnalysisResponse(BaseModel):
    analysis_available: bool
    mode_code: str
    mode_display_name: str
    rule_profile_name: str
    rule_profile_version: int
    run: AuctionAnalysisRunRead | None = None
    leaderboard: list[AnalysisLeaderboardEntryRead] = []
    analyses: list[AnalysisLeaderboardEntryRead] = []
    notice: str | None = None


class FranchiseAnalysisDetailResponse(BaseModel):
    run: AuctionAnalysisRunRead
    analysis: AnalysisLeaderboardEntryRead
    total_franchises: int
    squad_players_summary: list[dict[str, Any]] = []


class AuctionAnalysisRetryResponse(BaseModel):
    room_id: uuid.UUID
    analysis_run: AuctionAnalysisRunRead
    message: str
