from collections import defaultdict
import csv
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.ingestion.schemas import DataSourceInput, ImportJobReport
from app.ingestion.service import HistoricalIngestionService
from app.models import (
    DataImportJob,
    Franchise,
    Match,
    Player,
    PlayerMatchStatistics,
    PlayerSeason,
    PlayerSeasonStatistics,
    PlayerTeamHistory,
    Season,
)

CRICSHEET_SEASON_MAP = {
    "2007/08": 2008,
    "2009": 2009,
    "2009/10": 2010,
    "2011": 2011,
    "2012": 2012,
    "2013": 2013,
    "2014": 2014,
    "2015": 2015,
    "2016": 2016,
    "2017": 2017,
    "2018": 2018,
    "2019": 2019,
    "2020/21": 2020,
    "2021": 2021,
    "2022": 2022,
    "2023": 2023,
    "2024": 2024,
    "2025": 2025,
    "2026": 2026,
}

CRICSHEET_TEAM_CODE_MAP = {
    "Chennai Super Kings": "CSK",
    "Deccan Chargers": "DCH",
    "Delhi Capitals": "DC",
    "Delhi Daredevils": "DD",
    "Gujarat Lions": "GL",
    "Gujarat Titans": "GT",
    "Kings XI Punjab": "KXIP",
    "Kochi Tuskers Kerala": "KTK",
    "Kolkata Knight Riders": "KKR",
    "Lucknow Super Giants": "LSG",
    "Mumbai Indians": "MI",
    "Pune Warriors": "PWI",
    "Punjab Kings": "PBKS",
    "Rajasthan Royals": "RR",
    "Rising Pune Supergiant": "RPS",
    "Rising Pune Supergiants": "RPS",
    "Royal Challengers Bangalore": "RCB",
    "Royal Challengers Bengaluru": "RCB",
    "Sunrisers Hyderabad": "SRH",
}


def _load_people_register(people_csv: Path) -> dict[str, dict[str, str]]:
    register: dict[str, dict[str, str]] = {}
    with people_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            ident = (row.get("identifier") or "").strip()
            if ident:
                register[ident] = row
    return register


def _balls_to_overs(balls: int) -> Decimal:
    return Decimal(f"{balls // 6}.{balls % 6}")


def _round2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def import_cricsheet_archive(
    db: Session,
    people_csv_path: Path,
    ipl_json_dir: Path,
    access_date: date | None = None,
) -> ImportJobReport:
    """Import ODC-By licensed Cricsheet IPL matches, players, team history, and stats."""
    service = HistoricalIngestionService(db)
    source = service.get_or_register_source(
        DataSourceInput(
            source_name="Cricsheet IPL Match Archive & People Register",
            source_url="https://cricsheet.org/downloads/ipl_json.zip",
            publisher="Cricsheet",
            license_information="Open Data Commons Attribution License (ODC-By)",
            access_date=access_date or date.today(),
            reliability_status="VERIFIED",
        )
    )
    job = DataImportJob(
        source_id=source.id,
        dataset_name="cricsheet_ipl_json_2008_2026",
        import_status="running",
        started_at=datetime.now(timezone.utc),
    )
    db.add(job)
    db.flush()

    people_register = _load_people_register(people_csv_path)
    seasons_by_year = {s.year: s for s in db.scalars(select(Season)).all()}
    franchises_by_code = {f.code: f for f in db.scalars(select(Franchise)).all()}

    existing_players = {
        p.primary_identity_reference: p
        for p in db.scalars(
            select(Player).where(Player.primary_identity_reference.is_not(None))
        ).all()
    }
    existing_matches = {
        m.external_match_ref: m
        for m in db.scalars(
            select(Match).where(Match.external_match_ref.is_not(None))
        ).all()
    }

    # Aggregate season totals keyed by (player_ref, year)
    season_agg: dict[tuple[str, int], dict[str, Any]] = defaultdict(
        lambda: {
            "matches": 0,
            "innings": 0,
            "outs": 0,
            "runs": 0,
            "balls": 0,
            "fifties": 0,
            "hundreds": 0,
            "wickets": 0,
            "bowled_balls": 0,
            "runs_conceded": 0,
            "catches": 0,
            "best_wkts": -1,
            "best_runs": 999999,
            "last_team_code": None,
            "team_codes": set(),
            "is_batter": False,
            "is_bowler": False,
            "is_keeper": False,
        }
    )

    match_files = sorted(ipl_json_dir.glob("*.json"))
    processed = created = updated = 0

    for file_path in match_files:
        processed += 1
        match_key = f"cricsheet:{file_path.stem}"
        payload = json.loads(file_path.read_text(encoding="utf-8"))
        info = payload.get("info", {})
        season_year = CRICSHEET_SEASON_MAP.get(str(info.get("season")))
        if season_year is None or season_year not in seasons_by_year:
            continue
        season = seasons_by_year[season_year]

        teams = info.get("teams", [])
        home_code = CRICSHEET_TEAM_CODE_MAP.get(teams[0]) if len(teams) > 0 else None
        away_code = CRICSHEET_TEAM_CODE_MAP.get(teams[1]) if len(teams) > 1 else None
        home_franchise = franchises_by_code.get(home_code) if home_code else None
        away_franchise = franchises_by_code.get(away_code) if away_code else None

        dates = info.get("dates") or []
        match_date = date.fromisoformat(dates[0]) if dates else None
        event_info = info.get("event") or {}
        match_num = (
            str(event_info.get("match_number"))
            if event_info.get("match_number") is not None
            else event_info.get("stage")
        )
        outcome = info.get("outcome") or {}
        match_status = "no_result" if outcome.get("result") == "no result" else "completed"

        match_obj = existing_matches.get(match_key)
        if match_obj is None:
            match_obj = Match(
                season_id=season.id,
                match_number=str(match_num) if match_num else None,
                match_date=match_date,
                venue=info.get("venue"),
                home_franchise_id=home_franchise.id if home_franchise else None,
                away_franchise_id=away_franchise.id if away_franchise else None,
                match_status=match_status,
                source_status="VERIFIED",
                external_match_ref=match_key,
            )
            db.add(match_obj)
            db.flush()
            existing_matches[match_key] = match_obj
            created += 1
        else:
            updated += 1

        registry_people: dict[str, str] = (info.get("registry") or {}).get("people") or {}
        players_by_team: dict[str, list[str]] = info.get("players") or {}

        # Per-match player accumulators keyed by player_name
        match_stats: dict[str, dict[str, Any]] = {}
        for team_name, roster in players_by_team.items():
            t_code = CRICSHEET_TEAM_CODE_MAP.get(team_name)
            for p_name in roster:
                match_stats[p_name] = {
                    "team_code": t_code,
                    "batted": False,
                    "was_out": False,
                    "runs": 0,
                    "balls": 0,
                    "fours": 0,
                    "sixes": 0,
                    "wickets": 0,
                    "bowled_balls": 0,
                    "runs_conceded": 0,
                    "catches": 0,
                    "run_outs": 0,
                    "stumped": 0,
                }

        for inning in payload.get("innings", []):
            for over in inning.get("overs", []):
                for delivery in over.get("deliveries", []):
                    batter = delivery.get("batter")
                    bowler = delivery.get("bowler")
                    runs_info = delivery.get("runs") or {}
                    extras_info = delivery.get("extras") or {}

                    if batter in match_stats:
                        st = match_stats[batter]
                        st["batted"] = True
                        b_runs = int(runs_info.get("batter", 0))
                        st["runs"] += b_runs
                        if "wides" not in extras_info:
                            st["balls"] += 1
                        if b_runs == 4 and not runs_info.get("non_boundary"):
                            st["fours"] += 1
                        if b_runs == 6 and not runs_info.get("non_boundary"):
                            st["sixes"] += 1

                    if bowler in match_stats:
                        bst = match_stats[bowler]
                        if "wides" not in extras_info and "noballs" not in extras_info:
                            bst["bowled_balls"] += 1
                        # Byes and legbyes do not count against bowler runs conceded.
                        conceded = int(runs_info.get("total", 0)) - int(
                            extras_info.get("byes", 0)
                        ) - int(extras_info.get("legbyes", 0))
                        bst["runs_conceded"] += max(0, conceded)

                    for wicket in delivery.get("wickets", []):
                        p_out = wicket.get("player_out")
                        if p_out in match_stats:
                            match_stats[p_out]["was_out"] = True
                        kind = wicket.get("kind")
                        if bowler in match_stats and kind not in {
                            "run out",
                            "retired hurt",
                            "retired out",
                            "obstructing the field",
                        }:
                            match_stats[bowler]["wickets"] += 1

                        for fielder in wicket.get("fielders", []):
                            f_name = fielder.get("name")
                            if f_name in match_stats:
                                if kind == "caught":
                                    match_stats[f_name]["catches"] += 1
                                elif kind == "run out":
                                    match_stats[f_name]["run_outs"] += 1
                                elif kind == "stumped":
                                    match_stats[f_name]["stumped"] += 1

        existing_mstats = {
            ms.player_id: ms
            for ms in db.scalars(
                select(PlayerMatchStatistics).where(PlayerMatchStatistics.match_id == match_obj.id)
            ).all()
        }

        for p_name, st in match_stats.items():
            reg_id = registry_people.get(p_name)
            if not reg_id:
                continue
            ref_key = f"cricsheet:{reg_id}"
            player_obj = existing_players.get(ref_key)
            if player_obj is None:
                reg_row = people_register.get(reg_id, {})
                display = (reg_row.get("unique_name") or reg_row.get("name") or p_name).strip()
                player_obj = Player(
                    full_name=display,
                    display_name=p_name,
                    primary_identity_reference=ref_key,
                )
                db.add(player_obj)
                db.flush()
                existing_players[ref_key] = player_obj

            t_code = st["team_code"]
            franchise_obj = franchises_by_code.get(t_code) if t_code else None
            if player_obj.id not in existing_mstats:
                db.add(
                    PlayerMatchStatistics(
                        match_id=match_obj.id,
                        player_id=player_obj.id,
                        franchise_id=franchise_obj.id if franchise_obj else None,
                        runs=st["runs"] if st["batted"] else None,
                        balls_faced=st["balls"] if st["batted"] else None,
                        fours=st["fours"] if st["batted"] else None,
                        sixes=st["sixes"] if st["batted"] else None,
                        wickets=st["wickets"] if st["bowled_balls"] > 0 else None,
                        overs_bowled=(
                            _balls_to_overs(st["bowled_balls"])
                            if st["bowled_balls"] > 0
                            else None
                        ),
                        runs_conceded=st["runs_conceded"] if st["bowled_balls"] > 0 else None,
                        catches=st["catches"],
                        run_outs=st["run_outs"],
                        source_status="VERIFIED",
                    )
                )

            agg = season_agg[(ref_key, season_year)]
            agg["matches"] += 1
            if st["batted"]:
                agg["innings"] += 1
                agg["runs"] += st["runs"]
                agg["balls"] += st["balls"]
                if st["was_out"]:
                    agg["outs"] += 1
                if 50 <= st["runs"] < 100:
                    agg["fifties"] += 1
                elif st["runs"] >= 100:
                    agg["hundreds"] += 1
                if st["runs"] >= 10 or st["balls"] >= 10:
                    agg["is_batter"] = True
            if st["bowled_balls"] > 0:
                agg["wickets"] += st["wickets"]
                agg["bowled_balls"] += st["bowled_balls"]
                agg["runs_conceded"] += st["runs_conceded"]
                agg["is_bowler"] = True
                if st["wickets"] > agg["best_wkts"] or (
                    st["wickets"] == agg["best_wkts"] and st["runs_conceded"] < agg["best_runs"]
                ):
                    agg["best_wkts"] = st["wickets"]
                    agg["best_runs"] = st["runs_conceded"]
            if st["stumped"] > 0:
                agg["is_keeper"] = True
            agg["catches"] += st["catches"]
            if t_code:
                agg["last_team_code"] = t_code
                agg["team_codes"].add(t_code)

    # Upsert PlayerSeason, PlayerTeamHistory (match_appearance), and PlayerSeasonStatistics.
    existing_ps = {
        (ps.player_id, ps.season_id): ps
        for ps in db.scalars(select(PlayerSeason)).all()
    }
    existing_hist = {
        (h.player_id, h.season_id, h.franchise_id, h.association_type): h
        for h in db.scalars(select(PlayerTeamHistory)).all()
    }
    existing_sstats = {
        (ss.player_id, ss.season_id): ss
        for ss in db.scalars(select(PlayerSeasonStatistics)).all()
    }

    for (ref_key, year), agg in season_agg.items():
        player_obj = existing_players[ref_key]
        season_obj = seasons_by_year[year]

        if agg["is_keeper"]:
            role = "wicket_keeper"
        elif agg["is_batter"] and agg["is_bowler"]:
            role = "all_rounder"
        elif agg["is_bowler"]:
            role = "bowler"
        elif agg["is_batter"]:
            role = "batter"
        else:
            role = "unknown"

        last_franchise = (
            franchises_by_code.get(agg["last_team_code"]) if agg["last_team_code"] else None
        )
        ps_key = (player_obj.id, season_obj.id)
        if ps_key not in existing_ps:
            ps = PlayerSeason(
                player_id=player_obj.id,
                season_id=season_obj.id,
                role=role,
                season_team_id=last_franchise.id if last_franchise else None,
                eligibility_status="eligible",
                statistics_json={
                    "source": "Cricsheet",
                    "matches_appeared": agg["matches"],
                },
            )
            db.add(ps)
            existing_ps[ps_key] = ps

        for t_code in agg["team_codes"]:
            f_obj = franchises_by_code.get(t_code)
            if f_obj is None:
                continue
            h_key = (player_obj.id, season_obj.id, f_obj.id, "match_appearance")
            if h_key not in existing_hist:
                db.add(
                    PlayerTeamHistory(
                        player_id=player_obj.id,
                        season_id=season_obj.id,
                        franchise_id=f_obj.id,
                        association_type="match_appearance",
                        source_status="VERIFIED",
                    )
                )

        bat_avg = (
            _round2(Decimal(agg["runs"]) / Decimal(agg["outs"]))
            if agg["outs"] > 0
            else None
        )
        sr = (
            _round2((Decimal(agg["runs"]) * Decimal(100)) / Decimal(agg["balls"]))
            if agg["balls"] > 0
            else None
        )
        bowl_avg = (
            _round2(Decimal(agg["runs_conceded"]) / Decimal(agg["wickets"]))
            if agg["wickets"] > 0
            else None
        )
        econ = (
            _round2((Decimal(agg["runs_conceded"]) * Decimal(6)) / Decimal(agg["bowled_balls"]))
            if agg["bowled_balls"] > 0
            else None
        )
        best_fig = (
            f"{agg['best_wkts']}/{agg['best_runs']}" if agg["best_wkts"] >= 0 else None
        )

        ss_key = (player_obj.id, season_obj.id)
        if ss_key not in existing_sstats:
            db.add(
                PlayerSeasonStatistics(
                    player_id=player_obj.id,
                    season_id=season_obj.id,
                    matches_played=agg["matches"],
                    innings=agg["innings"],
                    runs=agg["runs"],
                    batting_average=bat_avg,
                    strike_rate=sr,
                    fifties=agg["fifties"],
                    hundreds=agg["hundreds"],
                    wickets=agg["wickets"],
                    bowling_average=bowl_avg,
                    economy_rate=econ,
                    best_bowling_figures=best_fig,
                    catches=agg["catches"],
                    source_status="VERIFIED",
                )
            )

    job.records_processed = processed
    job.records_created = created
    job.records_updated = updated
    job.records_rejected = 0
    job.import_status = "completed"
    job.completed_at = datetime.now(timezone.utc)
    db.commit()

    return ImportJobReport(
        job_id=job.id,
        source_id=job.source_id,
        dataset_name=job.dataset_name,
        import_status=job.import_status,
        records_processed=job.records_processed,
        records_created=job.records_created,
        records_updated=job.records_updated,
        records_rejected=job.records_rejected,
        errors=[],
        started_at=job.started_at,
        completed_at=job.completed_at,
    )


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 3:
        raise SystemExit("Usage: python -m app.ingestion.cricsheet <people.csv> <ipl_json_dir>")
    with get_session_factory()() as session:
        rep = import_cricsheet_archive(session, Path(sys.argv[1]), Path(sys.argv[2]))
        print(rep.model_dump_json())
