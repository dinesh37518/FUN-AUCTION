from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.models import (
    AuctionMode,
    AuctionModeFranchise,
    Era,
    Franchise,
    RetentionSlab,
    RuleProfile,
    Season,
    SeasonFranchise,
)

ERAS_DATA = [
    {
        "code": "vintage",
        "name": "Vintage Era (2008-2021)",
        "description": (
            "Inaugural and classic IPL seasons from 2008 through 2021, "
            "preserving original and transitional franchise identities."
        ),
        "status": "active",
    },
    {
        "code": "modern",
        "name": "Modern Era (2022-2027)",
        "description": (
            "Expanded 10-team IPL era from 2022 onward, including the "
            "provisional 2027 edition pending official verification."
        ),
        "status": "active",
    },
]

FRANCHISES_DATA = [
    {
        "code": "CSK",
        "name": "Chennai Super Kings",
        "short_name": "CSK",
        "description": "Chennai IPL franchise (competed 2008-2015 and 2018-present).",
        "is_custom": False,
        "status": "active",
    },
    {
        "code": "MI",
        "name": "Mumbai Indians",
        "short_name": "MI",
        "description": "Mumbai IPL franchise (competed 2008-present).",
        "is_custom": False,
        "status": "active",
    },
    {
        "code": "RCB",
        "name": "Royal Challengers Bengaluru",
        "short_name": "RCB",
        "description": (
            "Bengaluru IPL franchise (2008-present; formerly Royal Challengers Bangalore "
            "from 2008-2023)."
        ),
        "is_custom": False,
        "status": "active",
    },
    {
        "code": "KKR",
        "name": "Kolkata Knight Riders",
        "short_name": "KKR",
        "description": "Kolkata IPL franchise (competed 2008-present).",
        "is_custom": False,
        "status": "active",
    },
    {
        "code": "RR",
        "name": "Rajasthan Royals",
        "short_name": "RR",
        "description": "Jaipur IPL franchise (competed 2008-2015 and 2018-present).",
        "is_custom": False,
        "status": "active",
    },
    {
        "code": "DD",
        "name": "Delhi Daredevils",
        "short_name": "DD",
        "description": (
            "Historical Delhi franchise identity from 2008-2018 prior to rebranding "
            "as Delhi Capitals."
        ),
        "is_custom": False,
        "status": "renamed",
    },
    {
        "code": "DC",
        "name": "Delhi Capitals",
        "short_name": "DC",
        "description": "Delhi IPL franchise identity from 2019-present.",
        "is_custom": False,
        "status": "active",
    },
    {
        "code": "KXIP",
        "name": "Kings XI Punjab",
        "short_name": "KXIP",
        "description": (
            "Historical Punjab franchise identity from 2008-2020 prior to rebranding "
            "as Punjab Kings."
        ),
        "is_custom": False,
        "status": "renamed",
    },
    {
        "code": "PBKS",
        "name": "Punjab Kings",
        "short_name": "PBKS",
        "description": "Punjab IPL franchise identity from 2021-present.",
        "is_custom": False,
        "status": "active",
    },
    {
        "code": "DCH",
        "name": "Deccan Chargers",
        "short_name": "DCH",
        "description": "Historical Hyderabad franchise (2008-2012; terminated after 2012).",
        "is_custom": False,
        "status": "defunct",
    },
    {
        "code": "SRH",
        "name": "Sunrisers Hyderabad",
        "short_name": "SRH",
        "description": "Hyderabad IPL franchise (competed 2013-present).",
        "is_custom": False,
        "status": "active",
    },
    {
        "code": "KTK",
        "name": "Kochi Tuskers Kerala",
        "short_name": "KTK",
        "description": "Historical Kochi franchise (competed in 2011; terminated after 2011).",
        "is_custom": False,
        "status": "defunct",
    },
    {
        "code": "PWI",
        "name": "Pune Warriors India",
        "short_name": "PWI",
        "description": "Historical Pune franchise (competed 2011-2013; withdrew after 2013).",
        "is_custom": False,
        "status": "defunct",
    },
    {
        "code": "RPS",
        "name": "Rising Pune Supergiant",
        "short_name": "RPS",
        "description": (
            "Temporary two-season Pune franchise (competed 2016 as Rising Pune Supergiants "
            "and 2017 as Rising Pune Supergiant)."
        ),
        "is_custom": False,
        "status": "defunct",
    },
    {
        "code": "GL",
        "name": "Gujarat Lions",
        "short_name": "GL",
        "description": "Temporary two-season Rajkot franchise (competed 2016-2017).",
        "is_custom": False,
        "status": "defunct",
    },
    {
        "code": "GT",
        "name": "Gujarat Titans",
        "short_name": "GT",
        "description": "Ahmedabad IPL franchise (competed 2022-present).",
        "is_custom": False,
        "status": "active",
    },
    {
        "code": "LSG",
        "name": "Lucknow Super Giants",
        "short_name": "LSG",
        "description": "Lucknow IPL franchise (competed 2022-present).",
        "is_custom": False,
        "status": "active",
    },
]

# Verified historical team participation per IPL season (2008-2026)
HISTORICAL_PARTICIPATION: dict[int, list[str]] = {
    2008: ["CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "DCH"],
    2009: ["CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "DCH"],
    2010: ["CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "DCH"],
    2011: ["CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "DCH", "KTK", "PWI"],
    2012: ["CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "DCH", "PWI"],
    2013: ["CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "SRH", "PWI"],
    2014: ["CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "SRH"],
    2015: ["CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "SRH"],
    2016: ["MI", "RCB", "KKR", "DD", "KXIP", "SRH", "RPS", "GL"],
    2017: ["MI", "RCB", "KKR", "DD", "KXIP", "SRH", "RPS", "GL"],
    2018: ["CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "SRH"],
    2019: ["CSK", "MI", "RCB", "KKR", "RR", "DC", "KXIP", "SRH"],
    2020: ["CSK", "MI", "RCB", "KKR", "RR", "DC", "KXIP", "SRH"],
    2021: ["CSK", "MI", "RCB", "KKR", "RR", "DC", "PBKS", "SRH"],
    2022: ["CSK", "MI", "RCB", "KKR", "RR", "DC", "PBKS", "SRH", "GT", "LSG"],
    2023: ["CSK", "MI", "RCB", "KKR", "RR", "DC", "PBKS", "SRH", "GT", "LSG"],
    2024: ["CSK", "MI", "RCB", "KKR", "RR", "DC", "PBKS", "SRH", "GT", "LSG"],
    2025: ["CSK", "MI", "RCB", "KKR", "RR", "DC", "PBKS", "SRH", "GT", "LSG"],
    2026: ["CSK", "MI", "RCB", "KKR", "RR", "DC", "PBKS", "SRH", "GT", "LSG"],
}

PROVISIONAL_2027_FRANCHISES = [
    "CSK",
    "MI",
    "RCB",
    "KKR",
    "RR",
    "DC",
    "PBKS",
    "SRH",
    "GT",
    "LSG",
]

SIMULATION_FRANCHISE_LINEUP = [
    "CSK",
    "MI",
    "RCB",
    "KKR",
    "RR",
    "SRH",
    "DC",
    "PBKS",
    "GT",
    "LSG",
]

AUCTION_MODES_DATA = [
    {
        "code": "vintage",
        "display_name": "Vintage Mode",
        "description": (
            "Classic IPL auction pool covering verified auction registrations from "
            "2008 through 2017, played with the 10 active simulation franchises."
        ),
        "pool_start_year": 2008,
        "pool_end_year": 2017,
        "eligibility_rule": "auction_registered_in_range",
        "includes_provisional_2027": False,
        "status": "active",
    },
    {
        "code": "fiery",
        "display_name": "Fiery Mode",
        "description": (
            "Modern IPL auction pool covering verified auction registrations from "
            "2018 through 2027 (2027 remains provisional until officially verified), "
            "played with the 10 active simulation franchises."
        ),
        "pool_start_year": 2018,
        "pool_end_year": 2027,
        "eligibility_rule": "auction_registered_in_range",
        "includes_provisional_2027": True,
        "status": "active",
    },
]


@dataclass
class SeedSummary:
    """Summary counts returned after running the idempotent seed operation."""

    eras_total: int
    seasons_total: int
    franchises_total: int
    season_franchises_total: int
    auction_modes_total: int = 0
    mode_franchises_total: int = 0
    rule_profiles_total: int = 0


SIMULATION_RULE_PRESETS = [
    {
        "season_edition_code": "ipl_2015",
        "mode_code": "vintage",
        "version": 1,
        "name": "Vintage Mode Simulation Preset v1",
        "is_simulation_preset": True,
        "purse_cap_inr": 630_000_000,
        "min_squad_size": 16,
        "max_squad_size": 27,
        "max_overseas_players": 9,
        "playing_xi_size": 11,
        "max_overseas_in_xi": 4,
        "max_retentions": 5,
        "max_capped_retentions": 5,
        "max_uncapped_retentions": 5,
        "max_overseas_retentions": 4,
        "max_rtm_cards": 2,
        "rtm_enabled": True,
        "status": "published",
        "source_status": "PARTIALLY_VERIFIED",
        "config_json": {
            "rule_origin": "configurable_simulation_preset",
            "applies_as_historical_official_for_all_mode_years": False,
            "historical_accuracy_claimed": False,
            "note": "Configurable simulation ruleset for Vintage Mode (2008-2017).",
        },
        "slabs": [
            {"slot_order": 1, "player_category": "any", "deduction_inr": 125_000_000, "min_priority": 1},
            {"slot_order": 2, "player_category": "any", "deduction_inr": 95_000_000, "min_priority": 1},
            {"slot_order": 3, "player_category": "any", "deduction_inr": 75_000_000, "min_priority": 1},
            {"slot_order": 4, "player_category": "any", "deduction_inr": 55_000_000, "min_priority": 1},
            {"slot_order": 5, "player_category": "any", "deduction_inr": 40_000_000, "min_priority": 1},
        ],
    },
    {
        "season_edition_code": "ipl_2025",
        "mode_code": "fiery",
        "version": 1,
        "name": "Fiery Mode Simulation Preset v1",
        "is_simulation_preset": True,
        "purse_cap_inr": 1_200_000_000,
        "min_squad_size": 18,
        "max_squad_size": 25,
        "max_overseas_players": 8,
        "playing_xi_size": 11,
        "max_overseas_in_xi": 4,
        "max_retentions": 6,
        "max_capped_retentions": 5,
        "max_uncapped_retentions": 2,
        "max_overseas_retentions": 4,
        "max_rtm_cards": 6,
        "rtm_enabled": True,
        "status": "published",
        "source_status": "PARTIALLY_VERIFIED",
        "config_json": {
            "rule_origin": "configurable_simulation_preset",
            "applies_as_historical_official_for_all_mode_years": False,
            "combined_retention_rtm_cap": 6,
            "historical_accuracy_claimed": False,
            "note": "Configurable simulation ruleset for Fiery Mode (2018-2027).",
        },
        "slabs": [
            {"slot_order": 1, "player_category": "capped", "deduction_inr": 180_000_000, "min_priority": 1},
            {"slot_order": 2, "player_category": "capped", "deduction_inr": 140_000_000, "min_priority": 1},
            {"slot_order": 3, "player_category": "capped", "deduction_inr": 110_000_000, "min_priority": 1},
            {"slot_order": 4, "player_category": "capped", "deduction_inr": 180_000_000, "min_priority": 1},
            {"slot_order": 5, "player_category": "capped", "deduction_inr": 140_000_000, "min_priority": 1},
            {"slot_order": 1, "player_category": "uncapped", "deduction_inr": 40_000_000, "min_priority": 1},
            {"slot_order": 2, "player_category": "uncapped", "deduction_inr": 40_000_000, "min_priority": 1},
        ],
    },
    {
        "season_edition_code": "ipl_2027_provisional",
        "mode_code": "fiery",
        "version": 1,
        "name": "IPL 2027 Provisional Placeholder v1",
        "is_simulation_preset": True,
        "purse_cap_inr": 1_200_000_000,
        "min_squad_size": 18,
        "max_squad_size": 25,
        "max_overseas_players": 8,
        "playing_xi_size": 11,
        "max_overseas_in_xi": 4,
        "max_retentions": 5,
        "max_capped_retentions": 4,
        "max_uncapped_retentions": 2,
        "max_overseas_retentions": 4,
        "max_rtm_cards": 1,
        "rtm_enabled": True,
        "status": "provisional",
        "source_status": "UNVERIFIED",
        "config_json": {
            "provisional": True,
            "official_rules_verified": False,
            "note": "IPL 2027 official rules are not verified; provisional placeholder only.",
        },
        "slabs": [
            {"slot_order": 1, "player_category": "any", "deduction_inr": 180_000_000, "min_priority": 1},
            {"slot_order": 2, "player_category": "any", "deduction_inr": 140_000_000, "min_priority": 1},
            {"slot_order": 3, "player_category": "any", "deduction_inr": 110_000_000, "min_priority": 1},
            {"slot_order": 4, "player_category": "any", "deduction_inr": 80_000_000, "min_priority": 1},
            {"slot_order": 5, "player_category": "any", "deduction_inr": 40_000_000, "min_priority": 1},
        ],
    },
]


def _get_or_upsert_era(db: Session, payload: dict[str, str]) -> Era:
    era = db.scalar(select(Era).where(Era.code == payload["code"]))
    if era is None:
        era = Era(**payload)
        db.add(era)
        db.flush()
    else:
        era.name = payload["name"]
        era.description = payload["description"]
        era.status = payload["status"]
    return era


def _get_or_upsert_franchise(db: Session, payload: dict[str, object]) -> Franchise:
    franchise = db.scalar(select(Franchise).where(Franchise.code == payload["code"]))
    if franchise is None:
        franchise = Franchise(**payload)
        db.add(franchise)
        db.flush()
    else:
        franchise.name = str(payload["name"])
        franchise.short_name = str(payload["short_name"])
        franchise.description = str(payload["description"])
        franchise.is_custom = bool(payload["is_custom"])
        franchise.status = str(payload["status"])
    return franchise


def _get_or_upsert_season(
    db: Session,
    era_id,
    year: int,
    edition_code: str,
    display_name: str,
    status: str,
    data_status: str,
) -> Season:
    season = db.scalar(select(Season).where(Season.edition_code == edition_code))
    if season is None:
        season = Season(
            era_id=era_id,
            year=year,
            edition_code=edition_code,
            display_name=display_name,
            status=status,
            data_status=data_status,
        )
        db.add(season)
        db.flush()
    else:
        season.era_id = era_id
        season.year = year
        season.display_name = display_name
        season.status = status
        # Preserve higher verification state if datasets have already been imported.
        if season.data_status in ("UNVERIFIED", "MISSING"):
            season.data_status = data_status
    return season


def _upsert_season_franchise(
    db: Session,
    season_id,
    franchise_id,
    participation_type: str,
    is_historical: bool,
    display_order: int,
) -> SeasonFranchise:
    link = db.scalar(
        select(SeasonFranchise).where(
            SeasonFranchise.season_id == season_id,
            SeasonFranchise.franchise_id == franchise_id,
        )
    )
    if link is None:
        link = SeasonFranchise(
            season_id=season_id,
            franchise_id=franchise_id,
            participation_type=participation_type,
            is_historical=is_historical,
            display_order=display_order,
        )
        db.add(link)
        db.flush()
    else:
        link.participation_type = participation_type
        link.is_historical = is_historical
        link.display_order = display_order
    return link


def seed_initial_data(db: Session) -> SeedSummary:
    """Idempotently seed eras, 2008-2026 historical seasons, provisional 2027, and franchises."""
    eras_by_code = {item["code"]: _get_or_upsert_era(db, item) for item in ERAS_DATA}
    franchises_by_code = {
        str(item["code"]): _get_or_upsert_franchise(db, item) for item in FRANCHISES_DATA
    }

    for year in range(2008, 2027):
        era_code = "vintage" if year <= 2021 else "modern"
        season = _get_or_upsert_season(
            db=db,
            era_id=eras_by_code[era_code].id,
            year=year,
            edition_code=f"ipl_{year}",
            display_name=f"IPL {year}",
            status="completed",
            data_status="PARTIALLY_VERIFIED",
        )
        for order, franchise_code in enumerate(HISTORICAL_PARTICIPATION[year], start=1):
            _upsert_season_franchise(
                db=db,
                season_id=season.id,
                franchise_id=franchises_by_code[franchise_code].id,
                participation_type="historical",
                is_historical=True,
                display_order=order,
            )

    season_2027 = _get_or_upsert_season(
        db=db,
        era_id=eras_by_code["modern"].id,
        year=2027,
        edition_code="ipl_2027_provisional",
        display_name="IPL 2027 (Provisional)",
        status="provisional",
        data_status="UNVERIFIED",
    )
    for order, franchise_code in enumerate(PROVISIONAL_2027_FRANCHISES, start=1):
        _upsert_season_franchise(
            db=db,
            season_id=season_2027.id,
            franchise_id=franchises_by_code[franchise_code].id,
            participation_type="provisional",
            is_historical=False,
            display_order=order,
        )

    for mode_payload in AUCTION_MODES_DATA:
        mode = db.scalar(select(AuctionMode).where(AuctionMode.code == mode_payload["code"]))
        if mode is None:
            mode = AuctionMode(**mode_payload)
            db.add(mode)
            db.flush()
        else:
            mode.display_name = str(mode_payload["display_name"])
            mode.description = str(mode_payload["description"])
            mode.pool_start_year = int(mode_payload["pool_start_year"])
            mode.pool_end_year = int(mode_payload["pool_end_year"])
            mode.eligibility_rule = str(mode_payload["eligibility_rule"])
            mode.includes_provisional_2027 = bool(mode_payload["includes_provisional_2027"])
            mode.status = str(mode_payload["status"])

        for order, franchise_code in enumerate(SIMULATION_FRANCHISE_LINEUP, start=1):
            franchise = franchises_by_code[franchise_code]
            mode_link = db.scalar(
                select(AuctionModeFranchise).where(
                    AuctionModeFranchise.mode_id == mode.id,
                    AuctionModeFranchise.franchise_id == franchise.id,
                )
            )
            if mode_link is None:
                db.add(
                    AuctionModeFranchise(
                        mode_id=mode.id,
                        franchise_id=franchise.id,
                        display_order=order,
                        is_active=True,
                    )
                )
            else:
                mode_link.display_order = order
                mode_link.is_active = True

    seasons_by_edition = {
        s.edition_code: s for s in db.scalars(select(Season)).all()
    }
    modes_by_code = {
        m.code: m for m in db.scalars(select(AuctionMode)).all()
    }

    for preset in SIMULATION_RULE_PRESETS:
        target_season = seasons_by_edition.get(str(preset["season_edition_code"]))
        target_mode = modes_by_code.get(str(preset["mode_code"]))
        if target_season is None:
            continue

        profile = db.scalar(
            select(RuleProfile).where(
                RuleProfile.season_id == target_season.id,
                RuleProfile.version == int(preset["version"]),
            )
        )
        if profile is None:
            target_status = str(preset["status"])
            profile = RuleProfile(
                season_id=target_season.id,
                mode_id=target_mode.id if target_mode else None,
                version=int(preset["version"]),
                name=str(preset["name"]),
                is_simulation_preset=bool(preset["is_simulation_preset"]),
                purse_cap_inr=int(preset["purse_cap_inr"]),
                min_squad_size=int(preset["min_squad_size"]),
                max_squad_size=int(preset["max_squad_size"]),
                max_overseas_players=int(preset["max_overseas_players"]),
                playing_xi_size=int(preset["playing_xi_size"]),
                max_overseas_in_xi=int(preset["max_overseas_in_xi"]),
                max_retentions=int(preset["max_retentions"]),
                max_capped_retentions=preset["max_capped_retentions"],
                max_uncapped_retentions=preset["max_uncapped_retentions"],
                max_overseas_retentions=preset["max_overseas_retentions"],
                max_rtm_cards=int(preset["max_rtm_cards"]),
                rtm_enabled=bool(preset["rtm_enabled"]),
                config_json=dict(preset["config_json"]),
                # Stage as draft while inserting retention slabs, then finalize published state.
                status="draft" if target_status == "published" else target_status,
                source_status=str(preset["source_status"]),
            )
            db.add(profile)
            db.flush()

            for slab_def in preset["slabs"]:
                db.add(
                    RetentionSlab(
                        rule_profile_id=profile.id,
                        slot_order=int(slab_def["slot_order"]),
                        player_category=str(slab_def["player_category"]),
                        deduction_inr=int(slab_def["deduction_inr"]),
                        min_priority=int(slab_def["min_priority"]),
                    )
                )
            db.flush()

            if target_status == "published":
                profile.status = "published"
                profile.published_at = datetime.now(timezone.utc)
        elif profile.status != "published":
            for slab_def in preset["slabs"]:
                existing_slab = db.scalar(
                    select(RetentionSlab).where(
                        RetentionSlab.rule_profile_id == profile.id,
                        RetentionSlab.slot_order == int(slab_def["slot_order"]),
                        RetentionSlab.player_category == str(slab_def["player_category"]),
                    )
                )
                if existing_slab is None:
                    db.add(
                        RetentionSlab(
                            rule_profile_id=profile.id,
                            slot_order=int(slab_def["slot_order"]),
                            player_category=str(slab_def["player_category"]),
                            deduction_inr=int(slab_def["deduction_inr"]),
                            min_priority=int(slab_def["min_priority"]),
                        )
                    )

    db.commit()

    return SeedSummary(
        eras_total=len(db.scalars(select(Era)).all()),
        seasons_total=len(db.scalars(select(Season)).all()),
        franchises_total=len(db.scalars(select(Franchise)).all()),
        season_franchises_total=len(db.scalars(select(SeasonFranchise)).all()),
        auction_modes_total=len(db.scalars(select(AuctionMode)).all()),
        mode_franchises_total=len(db.scalars(select(AuctionModeFranchise)).all()),
        rule_profiles_total=len(db.scalars(select(RuleProfile)).all()),
    )


def main() -> None:
    session_factory = get_session_factory()
    with session_factory() as db:
        summary = seed_initial_data(db)
        print(
            "Seed complete: "
            f"eras={summary.eras_total}, "
            f"seasons={summary.seasons_total}, "
            f"franchises={summary.franchises_total}, "
            f"season_franchises={summary.season_franchises_total}, "
            f"auction_modes={summary.auction_modes_total}, "
            f"mode_franchises={summary.mode_franchises_total}, "
            f"rule_profiles={summary.rule_profiles_total}"
        )


if __name__ == "__main__":
    main()
