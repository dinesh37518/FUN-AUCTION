DATA_VERIFICATION_STATUSES = (
    "VERIFIED",
    "PARTIALLY_VERIFIED",
    "UNVERIFIED",
    "MISSING",
)

AUCTION_STATUSES = (
    "SOLD",
    "UNSOLD",
    "WITHDRAWN",
    "NOT_SOLD",
    "UNKNOWN",
)

TRANSACTION_TYPES = (
    "auction_purchase",
    "rtm_purchase",
    "auction_unsold",
    "auction_withdrawn",
    "retained",
    "traded",
    "replacement_signing",
    "other_movement",
    "unknown",
)

ORIGINAL_CURRENCIES = (
    "INR",
    "USD",
)

ORIGINAL_PRICE_UNITS = (
    "INR",
    "INR_LAKHS",
    "INR_CRORES",
    "USD",
    "USD_THOUSANDS",
)

PLAYER_ROLES = (
    "batter",
    "bowler",
    "all_rounder",
    "wicket_keeper",
    "unknown",
)
