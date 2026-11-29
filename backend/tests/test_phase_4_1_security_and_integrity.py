import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import uuid

from alembic import command
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import jwt
import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.main import app
from app.models import (
    AuctionMode,
    Franchise,
    Player,
    RetentionSlab,
    RuleProfile,
    Season,
    SimulationAuctionLot,
)
from app.services import (
    RuleConflictError,
    RuleEngineError,
    process_due_lot_timeouts,
    reconcile_franchise_purse,
    transition_room_state,
    validate_player_auction_eligibility,
)
from app.workers.timeout_worker import AuctionTimeoutWorker
from tests.conftest import build_alembic_config, jwt_headers, make_test_jwt

CTRL_ID = "ctrl-jwt-user"
CTRL_HEADERS = jwt_headers(CTRL_ID)


def _bid_headers(franchise_code: str) -> dict[str, str]:
    return jwt_headers(f"franchise:{franchise_code}")


def _seed_pool(db_session: Session, extra_players: int = 0) -> dict[str, Player]:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 4.1 Security Fixture",
        license_information="MIT",
        reliability_status="VERIFIED",
    )
    rows = [
        {
            "season_edition_code": "ipl_2024",
            "event_name": "2024 Auction",
            "full_name": "Fiery Captain Icon",
            "nationality_code": "IN",
            "player_category": "batter",
            "base_price_inr": 20_000_000,
            "auction_status": "SOLD",
            "winning_franchise_code": "CSK",
            "final_price_inr": 150_000_000,
            "source_status": "VERIFIED",
        },
        {
            "season_edition_code": "ipl_2024",
            "event_name": "2024 Auction",
            "full_name": "Fiery Verified Pacer",
            "nationality_code": "AU",
            "player_category": "bowler",
            "base_price_inr": 20_000_000,
            "auction_status": "SOLD",
            "winning_franchise_code": "MI",
            "final_price_inr": 80_000_000,
            "source_status": "VERIFIED",
        },
        {
            "season_edition_code": "ipl_2024",
            "event_name": "2024 Auction",
            "full_name": "Fiery Fallback Opener",
            "nationality_code": "IN",
            "player_category": "batter",
            "base_price_inr": None,
            "auction_status": "UNSOLD",
            "source_status": "PARTIALLY_VERIFIED",
        },
        {
            "season_edition_code": "ipl_2024",
            "event_name": "2024 Auction",
            "full_name": "Fiery Overseas Allrounder",
            "nationality_code": "ZA",
            "player_category": "all_rounder",
            "base_price_inr": 15_000_000,
            "auction_status": "UNSOLD",
            "source_status": "VERIFIED",
        },
    ]
    for idx in range(extra_players):
        rows.append(
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": f"Bench Domestic Squad Player {idx + 1}",
                "nationality_code": "IN",
                "player_category": "batter",
                "base_price_inr": 2_000_000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            }
        )
    service.import_auction_entries(
        rows,
        source,
        f"p41_fixture_{uuid.uuid4().hex[:6]}.json",
    )
    db_session.commit()
    return {p.full_name: p for p in db_session.scalars(select(Player)).all()}


def _create_room(
    client: TestClient,
    db_session: Session,
    *,
    is_private: bool = False,
    timer_duration_seconds: int = 30,
    bid_reset_seconds: int = 5,
    strict_completion_checks: bool = True,
    bid_increment_config: dict | None = None,
    rule_profile_id: str | None = None,
    allow_provisional_rules: bool = True,
    headers: dict[str, str] = CTRL_HEADERS,
) -> dict:
    if rule_profile_id is None:
        fiery_rule = db_session.scalar(
            select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
        )
        assert fiery_rule is not None
        rule_profile_id = str(fiery_rule.id)

    franchises = db_session.scalars(select(Franchise)).all()
    assignments = {f.code: f"franchise:{f.code}" for f in franchises}
    payload: dict = {
        "room_code": f"P41-{uuid.uuid4().hex[:8].upper()}",
        "name": "Phase 4.1 Hardened Room",
        "mode_code": "fiery",
        "rule_profile_id": rule_profile_id,
        "allow_provisional_rules": allow_provisional_rules,
        "is_private": is_private,
        "strict_completion_checks": strict_completion_checks,
        "cancellation_policy": "settle_executed_withdraw_pending",
        "timer_duration_seconds": timer_duration_seconds,
        "bid_reset_seconds": bid_reset_seconds,
        "franchise_assignments": assignments,
    }
    if bid_increment_config is not None:
        payload["bid_increment_config"] = bid_increment_config

    res = client.post("/api/v1/simulation-rooms", json=payload, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()


def _advance_room_to_live(
    client: TestClient, room_id: str, *, limit: int | None = 4
) -> list[dict]:
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            json={"target_state": "WAITING", "reason": "open lobby"},
            headers=CTRL_HEADERS,
        ).status_code
        == 200
    )
    gen_res = client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        json={"include_mode_pool": True, "limit": limit},
        headers=CTRL_HEADERS,
    )
    assert gen_res.status_code == 201, gen_res.text
    for target in ("READY", "LIVE"):
        tr_res = client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            json={"target_state": target, "reason": f"go {target}"},
            headers=CTRL_HEADERS,
        )
        assert tr_res.status_code == 200, tr_res.text
    return gen_res.json()


def _create_provisional_rule_with_slabs(
    db_session: Session,
    *,
    min_squad_size: int = 11,
    max_squad_size: int = 25,
    max_overseas_players: int = 8,
    purse_cap_inr: int = 1_200_000_000,
) -> RuleProfile:
    fiery_mode = db_session.scalar(select(AuctionMode).where(AuctionMode.code == "fiery"))
    season_2025 = db_session.scalar(select(Season).where(Season.year == 2025))
    assert fiery_mode is not None and season_2025 is not None
    existing_max_ver = (
        db_session.scalar(
            select(RuleProfile.version)
            .where(RuleProfile.season_id == season_2025.id)
            .order_by(RuleProfile.version.desc())
        )
        or 1
    )
    rp = RuleProfile(
        season_id=season_2025.id,
        mode_id=fiery_mode.id,
        version=existing_max_ver + 1,
        name=f"Provisional Rule {uuid.uuid4().hex[:6]}",
        status="provisional",
        is_simulation_preset=True,
        purse_cap_inr=purse_cap_inr,
        min_squad_size=min_squad_size,
        max_squad_size=max_squad_size,
        max_overseas_players=max_overseas_players,
        playing_xi_size=11,
        max_overseas_in_xi=4,
        max_retentions=5,
        max_rtm_cards=1,
        max_capped_retentions=5,
        max_uncapped_retentions=2,
        max_overseas_retentions=2,
        rtm_enabled=True,
    )
    db_session.add(rp)
    db_session.flush()
    db_session.add(
        RetentionSlab(
            rule_profile_id=rp.id,
            slot_order=1,
            player_category="any",
            deduction_inr=180_000_000,
            min_priority=1,
        )
    )
    db_session.commit()
    db_session.refresh(rp)
    return rp


# 1. JWT Authentication & Fail-Closed Configuration
def test_jwt_authentication_and_fail_closed_verification(
    client: TestClient, db_session: Session
) -> None:
    _seed_pool(db_session)
    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert fiery_rule is not None

    create_payload = {
        "room_code": f"AUTH-{uuid.uuid4().hex[:6].upper()}",
        "name": "Auth Gate Check",
        "mode_code": "fiery",
        "rule_profile_id": str(fiery_rule.id),
    }

    # Unauthenticated request -> 401
    assert client.post("/api/v1/simulation-rooms", json=create_payload).status_code == 401

    # Legacy spoofed headers ignored when dev_allow_header_auth=False -> 401
    assert (
        client.post(
            "/api/v1/simulation-rooms",
            json=create_payload,
            headers={"X-Actor-Id": "evil-ctrl", "X-Actor-Role": "controller", "X-Dev-Actor-Id": "evil-ctrl"},
        ).status_code
        == 401
    )

    # Expired JWT -> 401
    expired_tok = make_test_jwt(CTRL_ID, exp_delta_seconds=-60)
    assert (
        client.post(
            "/api/v1/simulation-rooms",
            json=create_payload,
            headers={"Authorization": f"Bearer {expired_tok}"},
        ).status_code
        == 401
    )

    # Malformed JWT -> 401
    assert (
        client.post(
            "/api/v1/simulation-rooms",
            json=create_payload,
            headers={"Authorization": "Bearer not.a.valid.jwt"},
        ).status_code
        == 401
    )

    # Wrong audience -> 401
    wrong_aud = make_test_jwt(CTRL_ID, audience="anon-other")
    assert (
        client.post(
            "/api/v1/simulation-rooms",
            json=create_payload,
            headers={"Authorization": f"Bearer {wrong_aud}"},
        ).status_code
        == 401
    )

    # Alg=none unsigned JWT -> 401
    unsigned_tok = jwt.encode(
        {
            "sub": CTRL_ID,
            "aud": "authenticated",
            "exp": int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()),
        },
        "",
        algorithm="none",
    )
    assert (
        client.post(
            "/api/v1/simulation-rooms",
            json=create_payload,
            headers={"Authorization": f"Bearer {unsigned_tok}"},
        ).status_code
        == 401
    )

    # Asymmetric RS256 verification via PEM public key
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")

    prev_override = app.dependency_overrides[get_settings]
    base_settings: Settings = prev_override()
    try:
        app.dependency_overrides[get_settings] = lambda: base_settings.model_copy(
            update={
                "supabase_jwt_secret": None,
                "supabase_jwt_public_key_pem": public_pem,
                "supabase_jwt_issuer": "https://test.supabase.co/auth/v1",
                "supabase_jwt_audience": "authenticated",
            }
        )
        rs_tok = jwt.encode(
            {
                "sub": "rs256-controller",
                "aud": "authenticated",
                "iss": "https://test.supabase.co/auth/v1",
                "exp": int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()),
            },
            private_pem,
            algorithm="RS256",
        )
        res_rs = client.post(
            "/api/v1/simulation-rooms",
            json=create_payload,
            headers={"Authorization": f"Bearer {rs_tok}"},
        )
        assert res_rs.status_code == 201, res_rs.text

        # Wrong issuer fails
        bad_iss = jwt.encode(
            {
                "sub": "rs256-controller",
                "aud": "authenticated",
                "iss": "https://attacker.example/auth/v1",
                "exp": int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()),
            },
            private_pem,
            algorithm="RS256",
        )
        assert (
            client.post(
                "/api/v1/simulation-rooms",
                json={**create_payload, "room_code": f"AUTH2-{uuid.uuid4().hex[:6].upper()}"},
                headers={"Authorization": f"Bearer {bad_iss}"},
            ).status_code
            == 401
        )

        # Fail closed (503) in production when verifier config is missing
        app.dependency_overrides[get_settings] = lambda: base_settings.model_copy(
            update={
                "environment": "production",
                "supabase_url": None,
                "supabase_jwks_url": None,
                "supabase_jwt_secret": None,
                "supabase_jwt_public_key_pem": None,
                "dev_allow_header_auth": False,
            }
        )
        assert (
            client.post(
                "/api/v1/simulation-rooms",
                json={**create_payload, "room_code": f"AUTH3-{uuid.uuid4().hex[:6].upper()}"},
                headers=CTRL_HEADERS,
            ).status_code
            == 503
        )
    finally:
        app.dependency_overrides[get_settings] = prev_override


# 2, 3, 4. Spoofed Controller, Cross-Franchise Bidding, Retention ACL & Actor Redaction
def test_controller_spoofing_cross_franchise_bid_and_retention_acls(
    client: TestClient, db_session: Session
) -> None:
    players = _seed_pool(db_session)
    room = _create_room(client, db_session)
    room_id = room["id"]

    # Public payload must redact actor identifiers
    assert "controller_id" not in room
    summary = client.get(f"/api/v1/simulation-rooms/{room_id}/franchises/summary").json()
    assert all("authorized_actor_id" not in f for f in summary["franchises"])

    captain_id = str(players["Fiery Captain Icon"].id)

    # Unauthenticated retention -> 401
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/retentions",
            json={
                "franchise_code": "CSK",
                "player_id": captain_id,
                "player_category": "capped",
                "slot_order": 1,
            },
        ).status_code
        == 401
    )

    # MI participant cannot set retention for CSK -> 403
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/retentions",
            json={
                "franchise_code": "CSK",
                "player_id": captain_id,
                "player_category": "capped",
                "slot_order": 1,
            },
            headers={**_bid_headers("MI"), "X-Actor-Id": "franchise:CSK", "X-Actor-Role": "controller"},
        ).status_code
        == 403
    )

    # CSK owner sets CSK retention, outsider/MI cannot delete it
    ret_res = client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        json={
            "franchise_code": "CSK",
            "player_id": captain_id,
            "player_category": "capped",
            "slot_order": 1,
        },
        headers=_bid_headers("CSK"),
    )
    assert ret_res.status_code == 201, ret_res.text
    retention_id = ret_res.json()["id"]

    assert (
        client.delete(
            f"/api/v1/simulation-rooms/{room_id}/retentions/{retention_id}",
            headers=_bid_headers("MI"),
        ).status_code
        == 403
    )
    assert (
        client.delete(
            f"/api/v1/simulation-rooms/{room_id}/retentions/{retention_id}",
            headers=_bid_headers("CSK"),
        ).status_code
        == 200
    )

    # Participant trying controller-only routes (even with X-Actor-Role=controller) -> 403
    spoof_ctrl_headers = {
        **_bid_headers("CSK"),
        "X-Actor-Id": CTRL_ID,
        "X-Actor-Role": "controller",
    }
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/generate-lots",
            json={"include_mode_pool": True, "limit": 4},
            headers=spoof_ctrl_headers,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            json={"target_state": "WAITING", "reason": "spoof attempt"},
            headers=spoof_ctrl_headers,
        ).status_code
        == 403
    )

    _advance_room_to_live(client, room_id, limit=4)

    open_res = client.post(f"/api/v1/simulation-rooms/{room_id}/lots/open-next", headers=CTRL_HEADERS)
    assert open_res.status_code == 200, open_res.text
    lot = open_res.json()
    lot_id = lot["id"]

    # Non-controller cannot finalize, recover, or process timeout
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/finalize",
            json={"outcome": "UNSOLD", "reason": "spoof"},
            headers=spoof_ctrl_headers,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/process-timeout",
            headers=spoof_ctrl_headers,
        ).status_code
        == 403
    )

    # CSK owner trying to bid for MI (even with X-Actor-Id spoof) -> 403
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/bids",
            json={
                "franchise_code": "MI",
                "bid_amount_inr": lot["base_price_inr"],
                "idempotency_key": "spoof-mi-bid",
            },
            headers={**_bid_headers("CSK"), "X-Actor-Id": "franchise:MI"},
        ).status_code
        == 403
    )

    # Outsider cannot bid for any franchise -> 403
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/bids",
            json={
                "franchise_code": "MI",
                "bid_amount_inr": lot["base_price_inr"],
                "idempotency_key": "outsider-bid",
            },
            headers=jwt_headers("outsider-user"),
        ).status_code
        == 403
    )


# 5. Private Room Isolation
def test_private_room_isolation_and_membership_acls(client: TestClient, db_session: Session) -> None:
    _seed_pool(db_session)
    priv_room = _create_room(client, db_session, is_private=True)
    pub_room = _create_room(client, db_session, is_private=False)
    priv_id = priv_room["id"]
    pub_id = pub_room["id"]

    assert priv_room["is_private"] is True
    gen_res = client.post(
        f"/api/v1/simulation-rooms/{priv_id}/generate-lots",
        json={"include_mode_pool": True, "limit": 2},
        headers=CTRL_HEADERS,
    )
    assert gen_res.status_code == 201
    priv_lot_id = gen_res.json()[0]["id"]

    # Grant explicit viewer membership to scout-viewer
    mem_res = client.post(
        f"/api/v1/simulation-rooms/{priv_id}/members",
        json={"user_id": "scout-viewer", "member_role": "viewer"},
        headers=CTRL_HEADERS,
    )
    assert mem_res.status_code == 201, mem_res.text

    # Unauthenticated list shows only public room
    anon_list = client.get("/api/v1/simulation-rooms").json()["items"]
    assert all(r["id"] != priv_id for r in anon_list)
    assert any(r["id"] == pub_id for r in anon_list)

    # Outsider cannot list or read any private room endpoint
    outsider = jwt_headers("outsider-user")
    outsider_list = client.get("/api/v1/simulation-rooms", headers=outsider).json()["items"]
    assert all(r["id"] != priv_id for r in outsider_list)

    for path in [
        f"/api/v1/simulation-rooms/{priv_id}",
        f"/api/v1/simulation-rooms/{priv_id}/lots",
        f"/api/v1/simulation-rooms/{priv_id}/lots/{priv_lot_id}/bids",
        f"/api/v1/simulation-rooms/{priv_id}/franchises/summary",
        f"/api/v1/simulation-rooms/{priv_id}/franchises/CSK/ledger",
        f"/api/v1/simulation-rooms/{priv_id}/events",
        f"/api/v1/simulation-rooms/{priv_id}/members",
    ]:
        assert client.get(path).status_code == 401
        assert client.get(path, headers=outsider).status_code == 403

    # Viewer and CSK participant CAN read private room endpoints, but viewer CANNOT mutate
    viewer = jwt_headers("scout-viewer")
    assert client.get(f"/api/v1/simulation-rooms/{priv_id}", headers=viewer).status_code == 200
    assert client.get(f"/api/v1/simulation-rooms/{priv_id}/lots", headers=viewer).status_code == 200
    assert (
        client.get(
            f"/api/v1/simulation-rooms/{priv_id}/franchises/summary",
            headers=_bid_headers("CSK"),
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{priv_id}/transition",
            json={"target_state": "WAITING", "reason": "viewer hack"},
            headers=viewer,
        ).status_code
        == 403
    )


# 6 & 7. Provisional RuleProfile & RetentionSlab Immutability Triggers + Concurrency
def test_provisional_rule_profile_and_slabs_immutable_once_room_locked(
    client: TestClient, db_session: Session, test_engine
) -> None:
    _seed_pool(db_session)
    rp = _create_provisional_rule_with_slabs(db_session)
    room = _create_room(client, db_session, rule_profile_id=str(rp.id), allow_provisional_rules=True)
    room_id = room["id"]

    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            json={"target_state": "WAITING", "reason": "lobby"},
            headers=CTRL_HEADERS,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/generate-lots",
            json={"include_mode_pool": True, "limit": 2},
            headers=CTRL_HEADERS,
        ).status_code
        == 201
    )

    # Mutable while room has rule_locked_at IS NULL
    db_session.execute(
        text("UPDATE rule_profiles SET max_squad_size = 24 WHERE id = :id"),
        {"id": rp.id},
    )
    db_session.commit()

    # Transition room WAITING -> READY -> sets rule_locked_at
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            json={"target_state": "READY", "reason": "lock rules"},
            headers=CTRL_HEADERS,
        ).status_code
        == 200
    )

    # Direct SQL mutation on provisional RuleProfile must fail at DB trigger
    with pytest.raises(DBAPIError, match="locked"):
        db_session.execute(
            text("UPDATE rule_profiles SET max_squad_size = 30 WHERE id = :id"),
            {"id": rp.id},
        )
        db_session.commit()
    db_session.rollback()

    # Direct SQL mutation & delete on child RetentionSlab must fail at DB trigger
    with pytest.raises(DBAPIError, match="cannot be modified|locked"):
        db_session.execute(
            text("UPDATE retention_slabs SET deduction_inr = 999 WHERE rule_profile_id = :id"),
            {"id": rp.id},
        )
        db_session.commit()
    db_session.rollback()

    with pytest.raises(DBAPIError, match="cannot be modified|locked"):
        db_session.execute(
            text("DELETE FROM retention_slabs WHERE rule_profile_id = :id"),
            {"id": rp.id},
        )
        db_session.commit()
    db_session.rollback()

    # Concurrent update vs READY lock serialization on a second provisional room
    rp2 = _create_provisional_rule_with_slabs(db_session, purse_cap_inr=1_200_000_000)
    room2 = _create_room(client, db_session, rule_profile_id=str(rp2.id), allow_provisional_rules=True)
    room2_id = uuid.UUID(room2["id"])
    client.post(
        f"/api/v1/simulation-rooms/{room2_id}/transition",
        json={"target_state": "WAITING", "reason": "lobby"},
        headers=CTRL_HEADERS,
    )
    client.post(
        f"/api/v1/simulation-rooms/{room2_id}/generate-lots",
        json={"include_mode_pool": True, "limit": 2},
        headers=CTRL_HEADERS,
    )

    SessionFactory = sessionmaker(bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False)

    def _update_rule_purse() -> str:
        with SessionFactory() as s:
            try:
                s.execute(
                    text("UPDATE rule_profiles SET purse_cap_inr = 1500000000 WHERE id = :id"),
                    {"id": rp2.id},
                )
                s.commit()
                return "updated"
            except DBAPIError:
                s.rollback()
                return "blocked_by_trigger"

    def _lock_room_ready() -> str:
        with SessionFactory() as s:
            transition_room_state(
                s,
                room_id=room2_id,
                target_state="READY",
                actor_id=CTRL_ID,
                actor_role="controller",
                reason="concurrent ready",
            )
            s.commit()
            return "locked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_upd = pool.submit(_update_rule_purse)
        f_lock = pool.submit(_lock_room_ready)
        upd_outcome = f_upd.result()
        lock_outcome = f_lock.result()

    assert lock_outcome == "locked"
    assert upd_outcome in ("updated", "blocked_by_trigger")
    db_session.expire_all()
    refreshed_rp2 = db_session.get(RuleProfile, rp2.id)
    assert refreshed_rp2 is not None
    if upd_outcome == "blocked_by_trigger":
        assert refreshed_rp2.purse_cap_inr == 1_200_000_000


# 8, 9, 10, 11. Timeout Worker, Concurrency Races, Expired Bid Rejection
def test_timeout_worker_concurrency_and_expired_bid_rejection(
    client: TestClient, db_session: Session, test_engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_pool(db_session)
    room = _create_room(client, db_session, timer_duration_seconds=30, bid_reset_seconds=5)
    room_id = uuid.UUID(room["id"])
    _advance_room_to_live(client, str(room_id), limit=4)

    # Lot 1: Place valid bid, expire deadline, run AuctionTimeoutWorker.run_once() -> SOLD
    lot1 = client.post(f"/api/v1/simulation-rooms/{room_id}/lots/open-next", headers=CTRL_HEADERS).json()
    lot1_id = uuid.UUID(lot1["id"])
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids",
            json={
                "franchise_code": "CSK",
                "bid_amount_inr": lot1["base_price_inr"],
                "idempotency_key": "worker-bid-1",
            },
            headers=_bid_headers("CSK"),
        ).status_code
        == 201
    )

    past = datetime.now(timezone.utc) - timedelta(seconds=10)
    db_session.execute(
        text("UPDATE simulation_auction_lots SET timer_deadline_at = :past WHERE id = :id"),
        {"past": past, "id": lot1_id},
    )
    db_session.commit()

    # Expired-lot bid rejection BEFORE worker clears it -> 409 Conflict
    res_too_late = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids",
        json={
            "franchise_code": "MI",
            "bid_amount_inr": lot1["base_price_inr"] + 2_500_000,
            "idempotency_key": "too-late-bid",
        },
        headers=_bid_headers("MI"),
    )
    assert res_too_late.status_code == 409

    TestSessionFactory = sessionmaker(bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr("app.workers.timeout_worker.get_session_factory", lambda: TestSessionFactory)

    worker = AuctionTimeoutWorker(interval_seconds=0.5)
    assert worker.run_once() == 1
    assert worker.run_once() == 0

    db_session.expire_all()
    sold_lot1 = db_session.get(SimulationAuctionLot, lot1_id)
    assert sold_lot1 is not None
    assert sold_lot1.lot_status == "SOLD"
    assert sold_lot1.sold_price_inr == lot1["base_price_inr"]
    _, _, purse_ok = reconcile_franchise_purse(db_session, room_id=room_id, franchise_code="CSK")
    assert purse_ok

    # Lot 2: Duplicate concurrent timeout worker execution -> exactly 1 finalization
    lot2 = client.post(f"/api/v1/simulation-rooms/{room_id}/lots/open-next", headers=CTRL_HEADERS).json()
    lot2_id = uuid.UUID(lot2["id"])
    db_session.execute(
        text("UPDATE simulation_auction_lots SET timer_deadline_at = :past WHERE id = :id"),
        {"past": past, "id": lot2_id},
    )
    db_session.commit()

    def _sweep_worker() -> list[uuid.UUID]:
        with TestSessionFactory() as s:
            ids = process_due_lot_timeouts(s)
            s.commit()
            return ids

    with ThreadPoolExecutor(max_workers=2) as pool:
        r1 = pool.submit(_sweep_worker)
        r2 = pool.submit(_sweep_worker)
        counts = len(r1.result()) + len(r2.result())
    assert counts == 1

    # Lot 3: Concurrent bid vs timeout sweep race -> no double finalization / inconsistent state
    lot3 = client.post(f"/api/v1/simulation-rooms/{room_id}/lots/open-next", headers=CTRL_HEADERS).json()
    lot3_id = uuid.UUID(lot3["id"])
    now_utc = datetime.now(timezone.utc)
    db_session.execute(
        text("UPDATE simulation_auction_lots SET timer_deadline_at = :dl WHERE id = :id"),
        {"dl": now_utc - timedelta(milliseconds=50), "id": lot3_id},
    )
    db_session.commit()

    from app.services import place_bid

    def _race_bid() -> str:
        with TestSessionFactory() as s:
            try:
                place_bid(
                    s,
                    room_id=room_id,
                    lot_id=lot3_id,
                    franchise_code="MI",
                    bid_amount_inr=lot3["base_price_inr"],
                    idempotency_key="race-bid-1",
                    actor_id="franchise:MI",
                    actor_role="participant",
                )
                s.commit()
                return "accepted"
            except RuleEngineError:
                s.rollback()
                return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_bid = pool.submit(_race_bid)
        f_tm = pool.submit(_sweep_worker)
        bid_status = f_bid.result()
        tm_ids = f_tm.result()

    assert bid_status == "rejected"
    if lot3_id not in tm_ids:
        # When place_bid acquired the lot row lock first, FOR UPDATE SKIP LOCKED skipped without deadlocking;
        # the subsequent sweep tick immediately picks up and finalizes the expired lot.
        assert worker.run_once() == 1
    db_session.expire_all()
    closed_lot3 = db_session.get(SimulationAuctionLot, lot3_id)
    assert closed_lot3 is not None and closed_lot3.lot_status == "UNSOLD"

    # Asyncio start/stop worker lifecycle check
    async def _exercise_lifecycle() -> None:
        w = AuctionTimeoutWorker(interval_seconds=0.5)
        await w.start()
        await asyncio.sleep(0.15)
        await w.stop()

    asyncio.run(_exercise_lifecycle())


# 12 & 13. Bid Increment Step Alignment & Stalled/Paused Lot Recovery
def test_bid_increment_step_alignment_and_lot_recovery(
    client: TestClient, db_session: Session
) -> None:
    _seed_pool(db_session)
    room = _create_room(
        client,
        db_session,
        bid_increment_config={
            "tiers": [
                {"up_to_inr": 100_000_000, "increment_inr": 2_500_000},
                {"up_to_inr": None, "increment_inr": 5_000_000},
            ]
        },
    )
    room_id = room["id"]
    _advance_room_to_live(client, room_id, limit=4)

    lots = client.get(f"/api/v1/simulation-rooms/{room_id}/lots").json()["items"]
    lot_with_verified = next((l for l in lots if l["historical_base_price_verified"]), lots[0])
    lot_fallback = next(
        (l for l in lots if l["provenance_label"] == "historical_missing_base_price_fallback"),
        None,
    )
    assert lot_fallback is not None and lot_fallback["historical_base_price_verified"] is False

    lot_id = lot_with_verified["id"]
    base_price = lot_with_verified["base_price_inr"]
    assert (
        client.post(f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/open", headers=CTRL_HEADERS).status_code
        == 200
    )

    # Misaligned opening bid -> 422
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/bids",
            json={"franchise_code": "CSK", "bid_amount_inr": base_price + 1_000_000, "idempotency_key": "mis-1"},
            headers=_bid_headers("CSK"),
        ).status_code
        == 422
    )

    # Valid opening bid at exact base_price
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/bids",
            json={"franchise_code": "CSK", "bid_amount_inr": base_price, "idempotency_key": "ok-1"},
            headers=_bid_headers("CSK"),
        ).status_code
        == 201
    )

    # Misaligned increment bid (+3M violates 2.5M step) -> 422
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/bids",
            json={"franchise_code": "MI", "bid_amount_inr": base_price + 3_000_000, "idempotency_key": "mis-2"},
            headers=_bid_headers("MI"),
        ).status_code
        == 422
    )

    # Valid step-aligned bid (+2.5M) -> 201
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/bids",
            json={"franchise_code": "MI", "bid_amount_inr": base_price + 2_500_000, "idempotency_key": "ok-2"},
            headers=_bid_headers("MI"),
        ).status_code
        == 201
    )

    # Force winning MI franchise into an unfinalizable state (fill max_squad_size)
    db_session.execute(
        text(
            "UPDATE simulation_franchise_states SET squad_size = 25 "
            "WHERE room_config_id = :rid AND franchise_id = (SELECT id FROM franchises WHERE code = 'MI')"
        ),
        {"rid": uuid.UUID(room_id)},
    )
    db_session.commit()

    # Normal SOLD finalization is blocked -> 422/409
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/finalize",
            json={"outcome": "SOLD", "reason": "attempt normal close"},
            headers=CTRL_HEADERS,
        ).status_code
        in (409, 422)
    )

    # Recover back to PENDING (preserves bids, clears active highest bid, does NOT mark UNSOLD)
    rec1 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/recover",
        json={"action": "REOPEN_PENDING", "reason": "MI exceeded squad limit during pause"},
        headers=CTRL_HEADERS,
    )
    assert rec1.status_code == 200, rec1.text
    assert rec1.json()["lot_status"] == "PENDING"
    assert rec1.json()["current_highest_bid_inr"] is None

    bids_hist = client.get(f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/bids").json()
    assert len(bids_hist) >= 2

    # Re-open, take another MI bid, force max_squad_size again, recover via WITHDRAW
    db_session.execute(
        text(
            "UPDATE simulation_franchise_states SET squad_size = 0 "
            "WHERE room_config_id = :rid AND franchise_id = (SELECT id FROM franchises WHERE code = 'MI')"
        ),
        {"rid": uuid.UUID(room_id)},
    )
    db_session.commit()
    assert (
        client.post(f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/open", headers=CTRL_HEADERS).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/bids",
            json={"franchise_code": "MI", "bid_amount_inr": base_price, "idempotency_key": "ok-reopen"},
            headers=_bid_headers("MI"),
        ).status_code
        == 201
    )
    db_session.execute(
        text(
            "UPDATE simulation_franchise_states SET squad_size = 25 "
            "WHERE room_config_id = :rid AND franchise_id = (SELECT id FROM franchises WHERE code = 'MI')"
        ),
        {"rid": uuid.UUID(room_id)},
    )
    db_session.commit()
    rec2 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/recover",
        json={"action": "WITHDRAW", "reason": "withdraw stalled lot"},
        headers=CTRL_HEADERS,
    )
    assert rec2.status_code == 200, rec2.text
    assert rec2.json()["lot_status"] == "WITHDRAWN"


# 14. Cancellation Across Every Lifecycle Stage (including post-SOLD)
def test_cancellation_policy_across_all_room_stages(client: TestClient, db_session: Session) -> None:
    players = _seed_pool(db_session, extra_players=2)
    captain_id = str(players["Fiery Captain Icon"].id)

    # A. Cancel from DRAFT
    r_draft = _create_room(client, db_session)
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{r_draft['id']}/transition",
            json={"target_state": "CANCELLED", "reason": "abort draft"},
            headers=CTRL_HEADERS,
        ).json()["status"]
        == "CANCELLED"
    )

    # B. Cancel from READY (after WAITING + generate-lots)
    r_ready = _create_room(client, db_session)
    client.post(
        f"/api/v1/simulation-rooms/{r_ready['id']}/transition",
        json={"target_state": "WAITING", "reason": "waiting"},
        headers=CTRL_HEADERS,
    )
    client.post(
        f"/api/v1/simulation-rooms/{r_ready['id']}/generate-lots",
        json={"include_mode_pool": True, "limit": 2},
        headers=CTRL_HEADERS,
    )
    client.post(
        f"/api/v1/simulation-rooms/{r_ready['id']}/transition",
        json={"target_state": "READY", "reason": "ready"},
        headers=CTRL_HEADERS,
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{r_ready['id']}/transition",
            json={"target_state": "CANCELLED", "reason": "abort ready"},
            headers=CTRL_HEADERS,
        ).json()["status"]
        == "CANCELLED"
    )

    # C. Cancel from WAITING with retentions locked preserves settled retention debit & reconciled ledger
    r_ret = _create_room(client, db_session)
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{r_ret['id']}/retentions",
            json={
                "franchise_code": "CSK",
                "player_id": captain_id,
                "player_category": "capped",
                "slot_order": 1,
            },
            headers=_bid_headers("CSK"),
        ).status_code
        == 201
    )
    client.post(
        f"/api/v1/simulation-rooms/{r_ret['id']}/transition",
        json={"target_state": "WAITING", "reason": "waiting"},
        headers=CTRL_HEADERS,
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{r_ret['id']}/lock-retentions",
            headers=CTRL_HEADERS,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{r_ret['id']}/transition",
            json={"target_state": "CANCELLED", "reason": "abort after retention lock"},
            headers=CTRL_HEADERS,
        ).json()["status"]
        == "CANCELLED"
    )
    _, _, ok_ret = reconcile_franchise_purse(
        db_session, room_id=uuid.UUID(r_ret["id"]), franchise_code="CSK"
    )
    assert ok_ret

    # D. Cancel from LIVE with previously SOLD lot + OPEN lot having active bid
    r_live = _create_room(client, db_session)
    r_live_id = r_live["id"]
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{r_live_id}/retentions",
            json={
                "franchise_code": "CSK",
                "player_id": captain_id,
                "player_category": "capped",
                "slot_order": 1,
            },
            headers=_bid_headers("CSK"),
        ).status_code
        == 201
    )
    _advance_room_to_live(client, r_live_id, limit=3)

    # Lot 1 -> SOLD to MI
    lot1 = client.post(f"/api/v1/simulation-rooms/{r_live_id}/lots/open-next", headers=CTRL_HEADERS).json()
    client.post(
        f"/api/v1/simulation-rooms/{r_live_id}/lots/{lot1['id']}/bids",
        json={"franchise_code": "MI", "bid_amount_inr": lot1["base_price_inr"], "idempotency_key": "sold-1"},
        headers=_bid_headers("MI"),
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{r_live_id}/lots/{lot1['id']}/finalize",
            json={"outcome": "SOLD", "reason": "sold before cancel"},
            headers=CTRL_HEADERS,
        ).json()["lot_status"]
        == "SOLD"
    )

    # Lot 2 -> OPEN with active CSK bid, NOT sold
    lot2 = client.post(f"/api/v1/simulation-rooms/{r_live_id}/lots/open-next", headers=CTRL_HEADERS).json()
    client.post(
        f"/api/v1/simulation-rooms/{r_live_id}/lots/{lot2['id']}/bids",
        json={"franchise_code": "CSK", "bid_amount_inr": lot2["base_price_inr"], "idempotency_key": "open-cancel"},
        headers=_bid_headers("CSK"),
    )

    cancel_live = client.post(
        f"/api/v1/simulation-rooms/{r_live_id}/transition",
        json={"target_state": "CANCELLED", "reason": "cancel mid-auction"},
        headers=CTRL_HEADERS,
    )
    assert cancel_live.status_code == 200
    assert cancel_live.json()["status"] == "CANCELLED"

    # Lot 1 remains SOLD, Lot 2 & remaining PENDING become WITHDRAWN, ledgers remain balanced
    lots_after = client.get(f"/api/v1/simulation-rooms/{r_live_id}/lots").json()["items"]
    statuses_by_id = {l["id"]: l["lot_status"] for l in lots_after}
    assert statuses_by_id[lot1["id"]] == "SOLD"
    assert statuses_by_id[lot2["id"]] == "WITHDRAWN"
    assert all(st in ("SOLD", "WITHDRAWN") for st in statuses_by_id.values())

    _, _, ok_csk = reconcile_franchise_purse(db_session, room_id=uuid.UUID(r_live_id), franchise_code="CSK")
    _, _, ok_mi = reconcile_franchise_purse(db_session, room_id=uuid.UUID(r_live_id), franchise_code="MI")
    assert ok_csk and ok_mi


# 15, 16, 17, 18. Lot Gen Idempotency, Eligibility Squad/Overseas Counters, Strict Completion
def test_lot_generation_idempotency_eligibility_and_strict_completion(
    client: TestClient, db_session: Session
) -> None:
    players = _seed_pool(db_session, extra_players=3)
    rp = _create_provisional_rule_with_slabs(
        db_session, min_squad_size=11, max_squad_size=12, max_overseas_players=1
    )
    room = _create_room(
        client,
        db_session,
        rule_profile_id=str(rp.id),
        allow_provisional_rules=True,
        strict_completion_checks=True,
    )
    room_id = room["id"]
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            json={"target_state": "WAITING", "reason": "waiting"},
            headers=CTRL_HEADERS,
        ).status_code
        == 200
    )

    # Idempotent lot generation replay vs conflicting payload
    res_g1 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        json={"include_mode_pool": True, "limit": 2, "idempotency_key": "gen-replay-1"},
        headers=CTRL_HEADERS,
    )
    assert res_g1.status_code == 201
    res_g2 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        json={"include_mode_pool": True, "limit": 2, "idempotency_key": "gen-replay-1"},
        headers=CTRL_HEADERS,
    )
    assert res_g2.status_code == 201
    assert [l["id"] for l in res_g1.json()] == [l["id"] for l in res_g2.json()]

    res_conflict = client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        json={"include_mode_pool": True, "limit": 5, "idempotency_key": "gen-replay-1"},
        headers=CTRL_HEADERS,
    )
    assert res_conflict.status_code == 409

    for st in ("READY", "LIVE"):
        assert (
            client.post(
                f"/api/v1/simulation-rooms/{room_id}/transition",
                json={"target_state": st, "reason": st},
                headers=CTRL_HEADERS,
            ).status_code
            == 200
        )

    # Cannot complete while pending lots remain OR franchises have squad_size < min_squad_size
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            json={"target_state": "COMPLETED", "reason": "too early"},
            headers=CTRL_HEADERS,
        ).status_code
        == 409
    )

    # Verify validate_player_auction_eligibility enforces f_state.squad_size & overseas_count
    rid = uuid.UUID(room_id)
    overseas_player = players["Fiery Overseas Allrounder"]
    domestic_player = players["Fiery Fallback Opener"]

    db_session.execute(
        text(
            "UPDATE simulation_franchise_states SET squad_size = 11, overseas_count = 1 "
            "WHERE room_config_id = :rid AND franchise_id = (SELECT id FROM franchises WHERE code = 'CSK')"
        ),
        {"rid": rid},
    )
    db_session.commit()
    ok_ov, reasons_ov = validate_player_auction_eligibility(
        db_session,
        room_id=rid,
        franchise_code="CSK",
        player_id=overseas_player.id,
        is_overseas=True,
    )
    assert not ok_ov and any("overseas" in r.lower() for r in reasons_ov)

    db_session.execute(
        text(
            "UPDATE simulation_franchise_states SET squad_size = 12, overseas_count = 0 "
            "WHERE room_config_id = :rid AND franchise_id = (SELECT id FROM franchises WHERE code = 'CSK')"
        ),
        {"rid": rid},
    )
    db_session.commit()
    ok_sq, reasons_sq = validate_player_auction_eligibility(
        db_session, room_id=rid, franchise_code="CSK", player_id=domestic_player.id
    )
    assert not ok_sq and any("max_squad_size" in r.lower() for r in reasons_sq)

    # Mark all lots UNSOLD and satisfy all 10 franchise squad sizes >= min_squad_size (11)
    while True:
        nxt = client.post(f"/api/v1/simulation-rooms/{room_id}/lots/open-next", headers=CTRL_HEADERS)
        if nxt.status_code in (404, 409):
            break
        assert nxt.status_code == 200
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{nxt.json()['id']}/finalize",
            json={"outcome": "UNSOLD", "reason": "done"},
            headers=CTRL_HEADERS,
        )

    # Still blocked because some franchises have squad_size < min_squad_size (11)
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            json={"target_state": "COMPLETED", "reason": "under min squad"},
            headers=CTRL_HEADERS,
        ).status_code
        == 409
    )

    db_session.execute(
        text("UPDATE simulation_franchise_states SET squad_size = 11 WHERE room_config_id = :rid"),
        {"rid": rid},
    )
    db_session.commit()

    done = client.post(
        f"/api/v1/simulation-rooms/{room_id}/transition",
        json={"target_state": "COMPLETED", "reason": "all constraints met"},
        headers=CTRL_HEADERS,
    )
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "COMPLETED"


# 19 & 20. Alembic Downgrade & Upgrade Cleanliness on Test DB
def test_alembic_downgrade_and_upgrade_cycle_for_phase_4_1(
    test_database_url: str, test_engine
) -> None:
    test_engine.dispose()
    cfg = build_alembic_config(test_database_url)

    command.downgrade(cfg, "5b0feba9b5b3")
    inspector_down = inspect(test_engine)
    assert "simulation_room_memberships" not in inspector_down.get_table_names()
    assert "simulation_room_lot_gen_receipts" not in inspector_down.get_table_names()

    command.upgrade(cfg, "head")
    inspector_up = inspect(test_engine)
    tables_up = set(inspector_up.get_table_names())
    assert "simulation_room_memberships" in tables_up
    assert "simulation_room_lot_gen_receipts" in tables_up
    assert "is_private" in {c["name"] for c in inspector_up.get_columns("simulation_room_configs")}
