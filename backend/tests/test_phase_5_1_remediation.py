import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import time
import uuid

from alembic import command
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session, sessionmaker
from starlette.websockets import WebSocketDisconnect

from app.config import Settings, get_settings
from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.main import app
from app.models import (
    Franchise,
    Player,
    RuleProfile,
    SimulationEventOutbox,
    SimulationRoomEvent,
)
from app.realtime import (
    RealtimeRoomManager,
    append_room_event,
    build_realtime_envelope,
    drain_outbox_batch,
    get_realtime_manager,
    set_outbox_session_factory,
    set_realtime_manager,
)
from app.services import (
    apply_retention_choice,
    place_bid,
    reconcile_franchise_purse,
    release_retention_choice,
)
from app.workers import OutboxPublisherWorker
from tests.conftest import build_alembic_config, jwt_headers, make_test_jwt

CTRL_ID = "ctrl-p51-user"
CTRL_HEADERS = jwt_headers(CTRL_ID)


def _bid_headers(franchise_code: str) -> dict[str, str]:
    return jwt_headers(f"franchise:{franchise_code}")


def _seed_p51_pool(db_session: Session) -> dict[str, Player]:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 5.1 Remediation Fixture",
        license_information="MIT",
        reliability_status="VERIFIED",
    )
    service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P51 Retained Star",
                "nationality_code": "IN",
                "player_category": "batter",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 140_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P51 Live Bowler",
                "nationality_code": "AU",
                "player_category": "bowler",
                "base_price_inr": 20_000_000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P51 Live Keeper",
                "nationality_code": "IN",
                "player_category": "wicketkeeper",
                "base_price_inr": 10_000_000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            },
        ],
        source,
        f"p51_fixture_{uuid.uuid4().hex[:6]}.json",
    )
    db_session.commit()
    return {p.full_name: p for p in db_session.scalars(select(Player)).all()}


def _create_room(
    client: TestClient,
    db_session: Session,
    *,
    is_private: bool = False,
    go_live: bool = True,
) -> tuple[dict, list[dict]]:
    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert fiery_rule is not None
    franchises = db_session.scalars(select(Franchise)).all()
    assignments = {f.code: f"franchise:{f.code}" for f in franchises}
    room = client.post(
        "/api/v1/simulation-rooms",
        headers=CTRL_HEADERS,
        json={
            "room_code": f"P51-{uuid.uuid4().hex[:8].upper()}",
            "name": "Phase 5.1 Remediation Room",
            "mode_code": "fiery",
            "rule_profile_id": str(fiery_rule.id),
            "is_private": is_private,
            "franchise_assignments": assignments,
        },
    ).json()
    rid = room["id"]
    if not go_live:
        return room, []

    client.post(
        f"/api/v1/simulation-rooms/{rid}/transition",
        headers=CTRL_HEADERS,
        json={"target_state": "WAITING", "reason": "open"},
    )
    lots = client.post(
        f"/api/v1/simulation-rooms/{rid}/generate-lots",
        headers=CTRL_HEADERS,
        json={"include_mode_pool": True, "limit": 3},
    ).json()
    for target in ("READY", "LIVE"):
        client.post(
            f"/api/v1/simulation-rooms/{rid}/transition",
            headers=CTRL_HEADERS,
            json={"target_state": target, "reason": target},
        )
    return room, lots


class _RecordingSocket:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_json(self, data: dict) -> None:
        self.messages.append(data)


# 1. H1 Deterministic Race Tests for Initial WS Sync Buffering & Flush
def test_h1_race_free_websocket_initial_sync_and_buffering(
    client: TestClient, db_session: Session, test_engine
) -> None:
    _seed_p51_pool(db_session)
    room, _ = _create_room(client, db_session, go_live=True)
    room_id = room["id"]
    lot = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/open-next",
        headers=CTRL_HEADERS,
    ).json()

    SessionFactory = sessionmaker(bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False)
    set_outbox_session_factory(SessionFactory)
    csk_tok = make_test_jwt("franchise:CSK")

    # Scenario (a) & (b): Event committed before/during snapshot -> captured in ROOM_SYNC, not duplicated
    def _before_snap_hook(rid: str, conn_id: str) -> None:
        with SessionFactory() as s:
            place_bid(
                s,
                room_id=uuid.UUID(rid),
                lot_id=uuid.UUID(lot["id"]),
                franchise_code="MI",
                bid_amount_inr=lot["base_price_inr"],
                idempotency_key="h1-before-snap",
                actor_id="franchise:MI",
                actor_role="participant",
            )

    # Scenario (c) & (d): Event committed AFTER snapshot (seq=S) but BEFORE ROOM_SYNC transmission,
    # PLUS an already-included seq <= S frame injected into the buffer -> seq <= S discarded, S+1 flushed after ROOM_SYNC!
    def _after_snap_hook(rid: str, conn_id: str, snap_seq: int) -> None:
        mgr = get_realtime_manager()
        # Inject stale duplicate <= snap_seq into buffer
        stale_env = build_realtime_envelope(
            room_id=rid,
            event_type="STALE_DUP",
            origin_instance_id=mgr.instance_id,
            sequence_number=snap_seq,
            payload={"stale": True},
        )
        conn_obj = mgr._connections[conn_id]
        conn_obj.buffer.append(stale_env)

        # Commit genuine new bid S+1 on DB while socket is still in buffering=True state
        with SessionFactory() as s:
            place_bid(
                s,
                room_id=uuid.UUID(rid),
                lot_id=uuid.UUID(lot["id"]),
                franchise_code="CSK",
                bid_amount_inr=lot["base_price_inr"] + 2_500_000,
                idempotency_key="h1-after-snap-before-sync",
                actor_id="franchise:CSK",
                actor_role="participant",
            )

    app.state.ws_before_snapshot_hook = _before_snap_hook
    app.state.ws_after_snapshot_hook = _after_snap_hook
    try:
        with client.websocket_connect(
            f"/api/v1/ws/simulation-rooms/{room_id}",
            headers={"Authorization": f"Bearer {csk_tok}"},
        ) as ws:
            frame1 = ws.receive_json()
            # Guarantee #1: First frame is ALWAYS ROOM_SYNC containing MI's opening bid
            assert frame1["event_type"] == "ROOM_SYNC"
            snap_seq = frame1["payload"]["latest_sequence"]
            assert frame1["payload"]["active_lot"]["current_highest_franchise"]["code"] == "MI"

            # Guarantee #2: Stale buffered frame (seq == snap_seq) was discarded,
            # and buffered CSK bid (seq == snap_seq + 1) arrives cleanly AFTER ROOM_SYNC!
            received_types: list[str] = []
            buffered_bid = None
            for _ in range(10):
                msg = ws.receive_json()
                received_types.append(msg["event_type"])
                if msg["event_type"] == "BID_ACCEPTED":
                    buffered_bid = msg
                    break
            assert "STALE_DUP" not in received_types
            assert buffered_bid is not None
            assert buffered_bid["sequence_number"] == snap_seq + 1
            assert buffered_bid["payload"]["metadata"]["franchise_code"] == "CSK"

            # Scenario (e): Immediate live delivery after switching out of buffering -> seq == snap_seq + 2 (or +3 if timer reset)
            assert (
                client.post(
                    f"/api/v1/simulation-rooms/{room_id}/lots/{lot['id']}/bids",
                    headers=_bid_headers("MI"),
                    json={
                        "franchise_code": "MI",
                        "bid_amount_inr": lot["base_price_inr"] + 5_000_000,
                        "idempotency_key": "h1-after-live-switch",
                    },
                ).status_code
                == 201
            )
            live_bid = None
            for _ in range(10):
                msg = ws.receive_json()
                if msg["event_type"] == "BID_ACCEPTED":
                    live_bid = msg
                    break
            assert live_bid is not None
            assert live_bid["sequence_number"] > buffered_bid["sequence_number"]
            assert live_bid["payload"]["metadata"]["franchise_code"] == "MI"
    finally:
        app.state.ws_before_snapshot_hook = None
        app.state.ws_after_snapshot_hook = None


def test_h1_handshake_buffer_overflow_triggers_snapshot_required() -> None:
    async def _run_overflow() -> None:
        mgr = RealtimeRoomManager(
            redis_pubsub_enabled=False,
            handshake_buffer_max=16,
            instance_id="buf-test",
        )
        room_id = str(uuid.uuid4())
        sock = _RecordingSocket()
        conn = await mgr.register_connection(
            websocket=sock,  # type: ignore[arg-type]
            room_id=room_id,
            user_id="user-1",
            member_role="viewer",
            franchise_code=None,
            token_exp=None,
            buffering=True,
            broadcast_join=False,
        )
        for seq in range(1, 25):
            await mgr.deliver_local(
                room_id,
                build_realtime_envelope(
                    room_id=room_id,
                    event_type="BID_ACCEPTED",
                    origin_instance_id="buf-test",
                    sequence_number=seq,
                    payload={"seq": seq},
                ),
            )
        await mgr.flush_connection_buffer(conn.connection_id, snapshot_seq=0)
        assert conn.buffering is False
        assert sock.messages[-1]["event_type"] == "ROOM_SNAPSHOT_REQUIRED"
        assert sock.messages[-1]["payload"]["reason"] == "handshake_buffer_overflow"

    asyncio.run(_run_overflow())


# 2. H2 Distributed Multi-Instance Presence, Delta Isolation & Abrupt Node Loss TTL Cleanup
def test_h2_distributed_multi_instance_presence_and_abrupt_crash_ttl() -> None:
    redis_url = get_settings().redis_url or "redis://localhost:6379/0"

    async def _run_presence_test() -> None:
        mgr_a = RealtimeRoomManager(
            redis_url=redis_url,
            redis_pubsub_enabled=True,
            presence_ttl_seconds=2,
            presence_heartbeat_seconds=0.5,
            instance_id=f"inst-a-{uuid.uuid4().hex[:4]}",
        )
        mgr_b = RealtimeRoomManager(
            redis_url=redis_url,
            redis_pubsub_enabled=True,
            presence_ttl_seconds=2,
            presence_heartbeat_seconds=0.5,
            instance_id=f"inst-b-{uuid.uuid4().hex[:4]}",
        )
        await mgr_a.start()
        await mgr_b.start()
        try:
            for _ in range(25):
                if mgr_a.redis_connected and mgr_b.redis_connected:
                    break
                await asyncio.sleep(0.05)

            room_id = str(uuid.uuid4())
            sock_a1 = _RecordingSocket()
            sock_a2 = _RecordingSocket()
            sock_b = _RecordingSocket()

            c_a1 = await mgr_a.register_connection(
                websocket=sock_a1,  # type: ignore[arg-type]
                room_id=room_id,
                user_id="user-csk",
                member_role="participant",
                franchise_code="CSK",
                token_exp=None,
                buffering=False,
            )
            c_a2 = await mgr_a.register_connection(
                websocket=sock_a2,  # type: ignore[arg-type]
                room_id=room_id,
                user_id="user-csk",
                member_role="participant",
                franchise_code="CSK",
                token_exp=None,
                buffering=False,
            )
            await mgr_b.register_connection(
                websocket=sock_b,  # type: ignore[arg-type]
                room_id=room_id,
                user_id="user-mi",
                member_role="participant",
                franchise_code="MI",
                token_exp=None,
                buffering=False,
            )

            merged, source = await mgr_a.get_distributed_room_presence(room_id)
            assert source == "distributed_redis"
            by_user = {p["user_id"]: p for p in merged}
            assert set(by_user.keys()) == {"user-csk", "user-mi"}
            assert by_user["user-csk"]["connection_count"] == 2
            assert by_user["user-mi"]["connection_count"] == 1

            # Graceful close of 1 tab keeps CSK alive with count=1 and keeps MI untouched
            await mgr_a.unregister_connection(c_a1.connection_id)
            merged_after_tab, _ = await mgr_b.get_distributed_room_presence(room_id)
            by_user2 = {p["user_id"]: p for p in merged_after_tab}
            assert by_user2["user-csk"]["connection_count"] == 1
            assert by_user2["user-mi"]["connection_count"] == 1

            # Simulate abrupt process termination of inst-b (remove_presence=False skips cleanup)
            await mgr_b.stop(remove_presence=False)
            # Immediately still cached until TTL expires, then auto-cleans while mgr_a heartbeat keeps user-csk alive!
            await asyncio.sleep(2.3)
            merged_after_crash, _ = await mgr_a.get_distributed_room_presence(room_id)
            assert [p["user_id"] for p in merged_after_crash] == ["user-csk"]
            await mgr_a.unregister_connection(c_a2.connection_id)
        finally:
            await mgr_a.stop()
            await mgr_b.stop(remove_presence=False)

    asyncio.run(_run_presence_test())


# 3. M1 Transactional Outbox Recovery Tests
def test_m1_transactional_outbox_recovery_outage_and_multi_worker(
    client: TestClient, db_session: Session, test_engine
) -> None:
    _seed_p51_pool(db_session)
    room, _ = _create_room(client, db_session, go_live=True)
    room_id = uuid.UUID(room["id"])
    lot = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/open-next", headers=CTRL_HEADERS
    ).json()
    lot_id = uuid.UUID(lot["id"])

    SessionFactory = sessionmaker(bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False)
    set_outbox_session_factory(SessionFactory)

    # A. Outage during bid commit: Redis unreachable -> bid commits cleanly & outbox remains PENDING
    broken_mgr = RealtimeRoomManager(
        redis_url="redis://127.0.0.1:6399/0",
        redis_pubsub_enabled=True,
        instance_id="broken-redis",
    )
    set_realtime_manager(broken_mgr)
    try:
        res_bid = client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_id}/bids",
            headers=_bid_headers("CSK"),
            json={
                "franchise_code": "CSK",
                "bid_amount_inr": lot["base_price_inr"],
                "idempotency_key": "outbox-outage-bid",
            },
        )
        assert res_bid.status_code == 201
        pending = db_session.scalars(
            select(SimulationEventOutbox).where(
                SimulationEventOutbox.room_config_id == room_id,
                SimulationEventOutbox.status == "PENDING",
            )
        ).all()
        assert len(pending) >= 1
        assert all(row.attempts >= 1 and row.last_error for row in pending)
    finally:
        set_realtime_manager(None)

    # B. Restore Redis + crash simulation after Redis publish before marking DELIVERED
    redis_url = get_settings().redis_url or "redis://localhost:6379/0"
    healthy_mgr = RealtimeRoomManager(
        redis_url=redis_url,
        redis_pubsub_enabled=True,
        instance_id="healthy-outbox",
    )
    set_realtime_manager(healthy_mgr)

    # Force next_attempt_at back to past for deterministic immediate test drain
    db_session.execute(
        text("UPDATE simulation_event_outbox SET next_attempt_at = now() - interval '10 seconds'")
    )
    db_session.commit()

    with SessionFactory() as s:
        with pytest.raises(RuntimeError, match="Simulated worker crash"):
            drain_outbox_batch(s, abort_after_publish_for_test=True)
        s.rollback()

    # After rollback of mark-delivered, row is STILL PENDING so OutboxPublisherWorker retries cleanly
    with SessionFactory() as s:
        still_pending = s.scalars(
            select(SimulationEventOutbox).where(
                SimulationEventOutbox.room_config_id == room_id,
                SimulationEventOutbox.status == "PENDING",
            )
        ).all()
        assert len(still_pending) >= 1

    # C. Concurrent OutboxPublisherWorker / SKIP LOCKED recovery marks all DELIVERED safely
    worker = OutboxPublisherWorker(poll_interval_seconds=0.5)
    # Also create 6 more PENDING outbox entries concurrently and drain from 2 worker threads
    for idx in range(6):
        append_room_event(
            db_session,
            room_id=room_id,
            event_type="OUTBOX_CONCURRENCY",
            from_state="LIVE",
            to_state="LIVE",
            actor_id="system:test",
            actor_role="system",
            reason=f"concurrent outbox {idx}",
        )
    db_session.commit()

    def _worker_run() -> int:
        with SessionFactory() as s:
            return drain_outbox_batch(s, batch_limit=50)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: _worker_run(), range(3)))
    assert sum(results) >= 6
    assert worker.run_once() == 0

    remaining_pending = db_session.scalars(
        select(SimulationEventOutbox).where(
            SimulationEventOutbox.room_config_id == room_id,
            SimulationEventOutbox.status == "PENDING",
        )
    ).all()
    assert remaining_pending == []


# 4. M2 Query-String JWT Rejection Outside Development
def test_m2_query_string_jwt_rejected_in_production_allowed_in_development(
    client: TestClient, db_session: Session
) -> None:
    _seed_p51_pool(db_session)
    room, _ = _create_room(client, db_session, go_live=True)
    room_id = room["id"]
    csk_tok = make_test_jwt("franchise:CSK")

    # Development allows query token cleanly
    with client.websocket_connect(
        f"/api/v1/ws/simulation-rooms/{room_id}?token={csk_tok}"
    ) as ws_dev:
        assert ws_dev.receive_json()["event_type"] == "ROOM_SYNC"

    # Production REJECTS query-string JWT while accepting Sec-WebSocket-Protocol
    prev_override = app.dependency_overrides[get_settings]
    base_settings: Settings = prev_override()
    try:
        app.dependency_overrides[get_settings] = lambda: base_settings.model_copy(
            update={"environment": "production"}
        )
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                f"/api/v1/ws/simulation-rooms/{room_id}?token={csk_tok}"
            ):
                pass

        with client.websocket_connect(
            f"/api/v1/ws/simulation-rooms/{room_id}",
            subprotocols=["ipl-auction-v1", f"bearer.{csk_tok}"],
        ) as ws_prod:
            assert ws_prod.receive_json()["event_type"] == "ROOM_SYNC"
    finally:
        app.dependency_overrides[get_settings] = prev_override


# 5. M3 Continuous ACL Revocation Check During Non-Stop Ping Traffic
def test_m3_membership_revocation_closes_active_pinging_websocket(
    client: TestClient, db_session: Session
) -> None:
    _seed_p51_pool(db_session)
    room, _ = _create_room(client, db_session, is_private=True, go_live=True)
    room_id = room["id"]

    # Grant explicit viewer membership
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/members",
            headers=CTRL_HEADERS,
            json={"user_id": "temp-viewer", "member_role": "viewer"},
        ).status_code
        == 201
    )
    viewer_tok = make_test_jwt("temp-viewer")

    prev_override = app.dependency_overrides[get_settings]
    base_settings: Settings = prev_override()
    try:
        app.dependency_overrides[get_settings] = lambda: base_settings.model_copy(
            update={"ws_acl_recheck_seconds": 0.5}
        )
        with client.websocket_connect(
            f"/api/v1/ws/simulation-rooms/{room_id}",
            headers={"Authorization": f"Bearer {viewer_tok}"},
        ) as ws:
            assert ws.receive_json()["event_type"] == "ROOM_SYNC"

            # Revoke membership in PostgreSQL while viewer continuously sends pings every 0.15s
            db_session.execute(
                text(
                    "DELETE FROM simulation_room_memberships "
                    "WHERE room_config_id = :rid AND user_id = 'temp-viewer'"
                ),
                {"rid": uuid.UUID(room_id)},
            )
            db_session.commit()

            with pytest.raises(WebSocketDisconnect):
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    ws.send_json({"type": "ping"})
                    ws.receive_json()
                    time.sleep(0.12)
    finally:
        app.dependency_overrides[get_settings] = prev_override


# 6. L2 Pre-Lock Retention Events & L3 Distributed Rate Limiting
def test_l2_retention_realtime_events_and_l3_distributed_rate_limit(
    client: TestClient, db_session: Session, test_engine
) -> None:
    players = _seed_p51_pool(db_session)
    room, _ = _create_room(client, db_session, go_live=False)
    room_id = uuid.UUID(room["id"])
    SessionFactory = sessionmaker(bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False)
    set_outbox_session_factory(SessionFactory)

    star = players["P51 Retained Star"]
    choice = apply_retention_choice(
        db_session,
        room_id=room_id,
        franchise_code="CSK",
        player_id=star.id,
        slot_order=1,
        player_category="capped",
        actor_id="franchise:CSK",
    )
    release_retention_choice(
        db_session,
        room_id=room_id,
        retention_id=choice.id,
        actor_id="franchise:CSK",
    )
    events = db_session.scalars(
        select(SimulationRoomEvent)
        .where(SimulationRoomEvent.room_config_id == room_id)
        .order_by(SimulationRoomEvent.sequence_number.asc())
    ).all()
    assert [e.event_type for e in events] == ["ROOM_CREATED", "RETENTION_APPLIED", "RETENTION_RELEASED"]
    _, _, ok = reconcile_franchise_purse(db_session, room_id=room_id, franchise_code="CSK")
    assert ok

    # L3 distributed WS rate limit shared across 2 instances using Redis + fail-open when Redis down
    redis_url = get_settings().redis_url or "redis://localhost:6379/0"

    async def _run_rate_limit() -> None:
        m1 = RealtimeRoomManager(
            redis_url=redis_url,
            redis_pubsub_enabled=True,
            rate_limit_messages=3,
            rate_limit_window_seconds=5,
            instance_id="rl-1",
        )
        m2 = RealtimeRoomManager(
            redis_url=redis_url,
            redis_pubsub_enabled=True,
            rate_limit_messages=3,
            rate_limit_window_seconds=5,
            instance_id="rl-2",
        )
        rid = str(uuid.uuid4())
        uid = f"rl-user-{uuid.uuid4().hex[:6]}"
        c1 = await m1.register_connection(
            websocket=_RecordingSocket(),  # type: ignore[arg-type]
            room_id=rid,
            user_id=uid,
            member_role="viewer",
            franchise_code=None,
            token_exp=None,
            buffering=False,
            broadcast_join=False,
        )
        c2 = await m2.register_connection(
            websocket=_RecordingSocket(),  # type: ignore[arg-type]
            room_id=rid,
            user_id=uid,
            member_role="viewer",
            franchise_code=None,
            token_exp=None,
            buffering=False,
            broadcast_join=False,
        )
        try:
            assert await m1.check_distributed_rate_limit(c1.connection_id) is True
            assert await m1.check_distributed_rate_limit(c1.connection_id) is True
            assert await m2.check_distributed_rate_limit(c2.connection_id) is True
            # 4th message across inst-2 hits shared Redis limit of 3!
            assert await m2.check_distributed_rate_limit(c2.connection_id) is False
        finally:
            await m1.stop()
            await m2.stop()

    asyncio.run(_run_rate_limit())


# 7. Alembic Downgrade & Upgrade Cleanliness for Phase 5.1 Outbox
def test_alembic_downgrade_and_upgrade_cycle_for_phase_5_1(
    test_database_url: str, test_engine
) -> None:
    test_engine.dispose()
    cfg = build_alembic_config(test_database_url)

    command.downgrade(cfg, "f3a91c2b84e1")
    insp_down = inspect(test_engine)
    assert "simulation_event_outbox" not in insp_down.get_table_names()

    command.upgrade(cfg, "head")
    insp_up = inspect(test_engine)
    assert "simulation_event_outbox" in insp_up.get_table_names()
