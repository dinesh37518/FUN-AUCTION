from datetime import date, datetime
from decimal import Decimal
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import (
    AUCTION_STATUSES,
    DATA_VERIFICATION_STATUSES,
    ORIGINAL_CURRENCIES,
    ORIGINAL_PRICE_UNITS,
    PLAYER_ROLES,
    TRANSACTION_TYPES,
)

MISSING_MARKERS = {"", "na", "n/a", "null", "none", "-", "--", "unknown_missing"}


def clean_optional_str(value: Any) -> str | None:
    """Normalize empty or placeholder strings into None without fabricating defaults."""
    if value is None:
        return None
    text = str(value).strip()
    if text.lower() in MISSING_MARKERS:
        return None
    return text


def parse_optional_int(value: Any, field_name: str) -> int | None:
    """Parse strict non-float integer values while returning None for missing placeholders."""
    cleaned = clean_optional_str(value)
    if cleaned is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} cannot be a boolean")
    if isinstance(value, float):
        raise ValueError(f"{field_name} must be an integer, never floating-point")
    if isinstance(value, int):
        return value
    if "." in cleaned:
        raise ValueError(f"{field_name} must be an integer, never floating-point")
    return int(cleaned.replace(",", ""))


def parse_optional_bool(value: Any) -> bool | None:
    """Parse boolean strings cleanly without guessing missing values."""
    if isinstance(value, bool):
        return value
    cleaned = clean_optional_str(value)
    if cleaned is None:
        return None
    lowered = cleaned.lower()
    if lowered in {"true", "1", "yes", "y"}:
        return True
    if lowered in {"false", "0", "no", "n"}:
        return False
    raise ValueError(f"Invalid boolean value: {value!r}")


class DataSourceInput(BaseModel):
    """Attribution metadata required for every historical dataset import."""

    source_name: str = Field(min_length=1, max_length=150)
    source_url: str | None = Field(default=None, max_length=500)
    publisher: str | None = Field(default=None, max_length=150)
    license_information: str | None = None
    access_date: date | None = None
    reliability_status: str = "UNVERIFIED"

    @field_validator("reliability_status")
    @classmethod
    def validate_reliability_status(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in DATA_VERIFICATION_STATUSES:
            raise ValueError(f"Unsupported reliability_status: {value}")
        return normalized


class PlayerSeasonIngestRecord(BaseModel):
    """Validated input record for player identity and season participation."""

    model_config = ConfigDict(extra="ignore")

    full_name: str = Field(min_length=1, max_length=150)
    display_name: str | None = Field(default=None, max_length=100)
    date_of_birth: date | None = None
    nationality_code: str | None = Field(default=None, max_length=8)
    primary_identity_reference: str | None = Field(default=None, max_length=120)
    season_edition_code: str | None = Field(default=None, max_length=64)
    season_year: int | None = Field(default=None, ge=2008, le=2100)
    role: str = "unknown"
    batting_style: str | None = Field(default=None, max_length=40)
    bowling_style: str | None = Field(default=None, max_length=64)
    is_overseas: bool | None = None
    is_capped: bool | None = None
    season_team_code: str | None = Field(default=None, max_length=16)
    eligibility_status: str = "unknown"
    association_type: str | None = None
    statistics_json: dict[str, Any] = Field(default_factory=dict)
    source_status: str = "UNVERIFIED"

    @field_validator(
        "display_name",
        "nationality_code",
        "primary_identity_reference",
        "season_edition_code",
        "batting_style",
        "bowling_style",
        "season_team_code",
        "association_type",
        mode="before",
    )
    @classmethod
    def normalize_strings(cls, value: Any) -> str | None:
        return clean_optional_str(value)

    @field_validator("date_of_birth", mode="before")
    @classmethod
    def normalize_dob(cls, value: Any) -> Any:
        if isinstance(value, date):
            return value
        return clean_optional_str(value)

    @field_validator("is_overseas", "is_capped", mode="before")
    @classmethod
    def normalize_bools(cls, value: Any) -> bool | None:
        return parse_optional_bool(value)

    @field_validator("role", mode="before")
    @classmethod
    def validate_role(cls, value: Any) -> str:
        cleaned = clean_optional_str(value)
        if cleaned is None:
            return "unknown"
        normalized = cleaned.lower().replace("-", "_").replace(" ", "_")
        if normalized not in PLAYER_ROLES:
            raise ValueError(f"Unsupported player role: {value}")
        return normalized

    @field_validator("source_status", mode="before")
    @classmethod
    def validate_source_status(cls, value: Any) -> str:
        cleaned = clean_optional_str(value)
        normalized = (cleaned or "UNVERIFIED").upper()
        if normalized not in DATA_VERIFICATION_STATUSES:
            raise ValueError(f"Unsupported source_status: {value}")
        return normalized


class AuctionEntryIngestRecord(BaseModel):
    """Validated input record for an auction registration/outcome entry."""

    model_config = ConfigDict(extra="ignore")

    season_edition_code: str | None = Field(default=None, max_length=64)
    season_year: int | None = Field(default=None, ge=2008, le=2100)
    event_name: str = Field(min_length=1, max_length=150)
    event_type: str = "unknown"
    auction_date: date | None = None
    location: str | None = Field(default=None, max_length=120)
    full_name: str = Field(min_length=1, max_length=150)
    display_name: str | None = Field(default=None, max_length=100)
    date_of_birth: date | None = None
    nationality_code: str | None = Field(default=None, max_length=8)
    primary_identity_reference: str | None = Field(default=None, max_length=120)
    registration_number: str | None = Field(default=None, max_length=64)
    player_category: str | None = Field(default=None, max_length=64)
    base_price_inr: int | None = Field(default=None, ge=0)
    auction_status: str = "UNKNOWN"
    final_price_inr: int | None = Field(default=None, ge=0)
    winning_franchise_code: str | None = Field(default=None, max_length=16)
    sequence_number: int | None = Field(default=None, ge=1)
    transaction_type: str = "unknown"
    original_currency: str | None = Field(default=None, max_length=8)
    original_price_unit: str | None = Field(default=None, max_length=24)
    original_base_price: Decimal | None = Field(default=None, ge=0)
    original_final_price: Decimal | None = Field(default=None, ge=0)
    source_status: str = "UNVERIFIED"

    @field_validator(
        "season_edition_code",
        "location",
        "display_name",
        "nationality_code",
        "primary_identity_reference",
        "registration_number",
        "player_category",
        "winning_franchise_code",
        mode="before",
    )
    @classmethod
    def normalize_strings(cls, value: Any) -> str | None:
        return clean_optional_str(value)

    @field_validator("date_of_birth", "auction_date", mode="before")
    @classmethod
    def normalize_dates(cls, value: Any) -> Any:
        if isinstance(value, date):
            return value
        return clean_optional_str(value)

    @field_validator("base_price_inr", mode="before")
    @classmethod
    def normalize_base_price(cls, value: Any) -> int | None:
        return parse_optional_int(value, "base_price_inr")

    @field_validator("final_price_inr", mode="before")
    @classmethod
    def normalize_final_price(cls, value: Any) -> int | None:
        return parse_optional_int(value, "final_price_inr")

    @field_validator("sequence_number", mode="before")
    @classmethod
    def normalize_sequence(cls, value: Any) -> int | None:
        return parse_optional_int(value, "sequence_number")

    @field_validator("auction_status", mode="before")
    @classmethod
    def validate_auction_status(cls, value: Any) -> str:
        cleaned = clean_optional_str(value)
        if cleaned is None:
            return "UNKNOWN"
        normalized = cleaned.upper().replace(" ", "_")
        if normalized not in AUCTION_STATUSES:
            raise ValueError(f"Unsupported auction_status: {value}")
        return normalized

    @field_validator("source_status", mode="before")
    @classmethod
    def validate_source_status(cls, value: Any) -> str:
        cleaned = clean_optional_str(value)
        normalized = (cleaned or "UNVERIFIED").upper()
        if normalized not in DATA_VERIFICATION_STATUSES:
            raise ValueError(f"Unsupported source_status: {value}")
        return normalized

    @field_validator("transaction_type", mode="before")
    @classmethod
    def validate_transaction_type(cls, value: Any) -> str:
        cleaned = clean_optional_str(value)
        normalized = (cleaned or "unknown").lower()
        if normalized not in TRANSACTION_TYPES:
            raise ValueError(f"Unsupported transaction_type: {value}")
        return normalized

    @field_validator("original_currency", mode="before")
    @classmethod
    def validate_original_currency(cls, value: Any) -> str | None:
        cleaned = clean_optional_str(value)
        if cleaned is None:
            return None
        normalized = cleaned.upper()
        if normalized not in ORIGINAL_CURRENCIES:
            raise ValueError(f"Unsupported original_currency: {value}")
        return normalized

    @field_validator("original_price_unit", mode="before")
    @classmethod
    def validate_original_price_unit(cls, value: Any) -> str | None:
        cleaned = clean_optional_str(value)
        if cleaned is None:
            return None
        normalized = cleaned.upper()
        if normalized not in ORIGINAL_PRICE_UNITS:
            raise ValueError(f"Unsupported original_price_unit: {value}")
        return normalized

    @field_validator("original_base_price", "original_final_price", mode="before")
    @classmethod
    def normalize_original_prices(cls, value: Any) -> Decimal | None:
        if isinstance(value, Decimal):
            return value
        if isinstance(value, float):
            raise ValueError("Original prices must be Decimal/int/string, never float")
        cleaned = clean_optional_str(value)
        if cleaned is None:
            return None
        return Decimal(cleaned.replace(",", ""))

    @model_validator(mode="after")
    def validate_sold_transaction_consistency(self) -> "AuctionEntryIngestRecord":
        if self.auction_status == "SOLD" and self.transaction_type in {
            "retained",
            "traded",
            "replacement_signing",
            "other_movement",
        }:
            raise ValueError(
                f"Non-auction movement {self.transaction_type!r} cannot be marked SOLD"
            )
        if self.transaction_type == "unknown":
            if self.auction_status == "SOLD":
                self.transaction_type = "auction_purchase"
            elif self.auction_status == "UNSOLD":
                self.transaction_type = "auction_unsold"
            elif self.auction_status == "WITHDRAWN":
                self.transaction_type = "auction_withdrawn"
        return self


class PlayerSeasonStatsIngestRecord(BaseModel):
    """Validated input record for verified season-level aggregate player statistics."""

    model_config = ConfigDict(extra="ignore")

    season_edition_code: str | None = Field(default=None, max_length=64)
    season_year: int | None = Field(default=None, ge=2008, le=2100)
    full_name: str = Field(min_length=1, max_length=150)
    date_of_birth: date | None = None
    nationality_code: str | None = Field(default=None, max_length=8)
    primary_identity_reference: str | None = Field(default=None, max_length=120)
    matches_played: int | None = Field(default=None, ge=0)
    innings: int | None = Field(default=None, ge=0)
    runs: int | None = Field(default=None, ge=0)
    batting_average: Decimal | None = None
    strike_rate: Decimal | None = None
    fifties: int | None = Field(default=None, ge=0)
    hundreds: int | None = Field(default=None, ge=0)
    wickets: int | None = Field(default=None, ge=0)
    bowling_average: Decimal | None = None
    economy_rate: Decimal | None = None
    best_bowling_figures: str | None = Field(default=None, max_length=16)
    catches: int | None = Field(default=None, ge=0)
    source_status: str = "UNVERIFIED"

    @field_validator(
        "season_edition_code",
        "nationality_code",
        "primary_identity_reference",
        "best_bowling_figures",
        mode="before",
    )
    @classmethod
    def normalize_strings(cls, value: Any) -> str | None:
        return clean_optional_str(value)

    @field_validator("date_of_birth", mode="before")
    @classmethod
    def normalize_dob(cls, value: Any) -> Any:
        if isinstance(value, date):
            return value
        return clean_optional_str(value)

    @field_validator(
        "matches_played",
        "innings",
        "runs",
        "fifties",
        "hundreds",
        "wickets",
        "catches",
        mode="before",
    )
    @classmethod
    def normalize_counts(cls, value: Any, info) -> int | None:
        return parse_optional_int(value, info.field_name)

    @field_validator("batting_average", "strike_rate", "bowling_average", "economy_rate", mode="before")
    @classmethod
    def normalize_decimals(cls, value: Any) -> Decimal | None:
        if isinstance(value, Decimal):
            return value
        cleaned = clean_optional_str(value)
        if cleaned is None:
            return None
        return Decimal(cleaned)

    @field_validator("source_status", mode="before")
    @classmethod
    def validate_source_status(cls, value: Any) -> str:
        cleaned = clean_optional_str(value)
        normalized = (cleaned or "UNVERIFIED").upper()
        if normalized not in DATA_VERIFICATION_STATUSES:
            raise ValueError(f"Unsupported source_status: {value}")
        return normalized


class ImportErrorItem(BaseModel):
    """Single row validation or reconciliation error captured during import."""

    row_number: int
    reason: str
    raw_identifier: str | None = None


class ImportJobReport(BaseModel):
    """Summary returned after executing a historical dataset import job."""

    job_id: uuid.UUID
    source_id: uuid.UUID
    dataset_name: str
    import_status: str
    records_processed: int
    records_created: int
    records_updated: int
    records_rejected: int
    errors: list[ImportErrorItem]
    started_at: datetime | None
    completed_at: datetime | None
