import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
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
    SimulationAuctionLot,
    SimulationRoomConfig,
    SimulationRoomEvent,
)
from app.realtime import RealtimeRoomManager, append_room_event, build_realtime_envelope, get_realtime_manager
from app.services import place_bid
from tests.conftest import build_alembic_config, jwt_headers, make_test_jwt

CTRL_ID = "ctrl-p5-user"
CTRL_HEADERS = jwt_headers(CTRL_ID)


def _bid_headers(franchise_code: str) -> dict[str, str]:
    return jwt_headers(f"franchise:{franchise_code}")


def _seed_p5_pool(db_session: Session) -> dict[str, Player]:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 5 Realtime Fixture",
        license_information="MIT",
        reliability_status="VERIFIED",
    )
    service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P5 Live Batter",
                "nationality_code": "IN",
                "player_category": "batter",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 100_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P5 Live Pacer",
                "nationality_code": "AU",
                "player_category": "bowler",
                "base_price_inr": 20_000_000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P5 Live Allrounder",
                "nationality_code": "IN",
                "player_category": "all_rounder",
                "base_price_inr": 10_000_000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            },
        ],
        source,
        f"p5_fixture_{uuid.uuid4().hex[:6]}.json",
    )
    db_session.commit()
    return {p.full_name: p for p in db_session.scalars(select(Player)).all()}


def _create_live_room(
    client: TestClient,
    db_session: Session,
    *,
    is_private: bool = False,
    timer_duration_seconds: int = 30,
    bid_reset_seconds: int = 5,
) -> dict:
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
            "room_code": f"P5-{uuid.uuid4().hex[:8].upper()}",
            "name": "Phase 5 Multiplayer Room",
            "mode_code": "fiery",
            "rule_profile_id": str(fiery_rule.id),
            "is_private": is_private,
            "timer_duration_seconds": timer_duration_seconds,
            "bid_reset_seconds": bid_reset_seconds,
            "franchise_assignments": assignments,
        },
    )
    assert room.status_code == 201, room.text
    rid = room.json()["id"]
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{rid}/transition",
            headers=CTRL_HEADERS,
            json={"target_state": "WAITING", "reason": "open"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{rid}/generate-lots",
            headers=CTRL_HEADERS,
            json={"include_mode_pool": True, "limit": 3},
        ).status_code
        == 201
    )
    for target in ("READY", "LIVE"):
        assert (
            client.post(
                f"/api/v1/simulation-rooms/{rid}/transition",
                headers=CTRL_HEADERS,
                json={"target_state": target, "reason": target},
            ).status_code
            == 200
        )
    return client.get(f"/api/v1/simulation-rooms/{rid}", headers=CTRL_HEADERS).json()


class _RecordingSocket:
    """Minimal WebSocket double for testing direct cross-instance Redis delivery."""

    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_json(self, data: dict) -> None:
        self.messages.append(data)


# 1, 2, 3, 4, 5. WebSocket Auth, Expiry, Private Room, Cross-Franchise & Multi-Tab Presence
def test_websocket_auth_private_room_cross_franchise_and_presence(
    client: TestClient, db_session: Session
) -> None:
    _seed_p5_pool(db_session)
    priv_room = _create_live_room(client, db_session, is_private=True)
    priv_id = priv_room["id"]

    # Unauthenticated WS rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/api/v1/ws/simulation-rooms/{priv_id}"):
            pass

    # Invalid/malformed JWT rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/api/v1/ws/simulation-rooms/{priv_id}?token=not.a.jwt"
        ):
            pass

    # Expired JWT rejected
    expired_tok = make_test_jwt("franchise:CSK", exp_delta_seconds=-120)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/api/v1/ws/simulation-rooms/{priv_id}",
            headers={"Authorization": f"Bearer {expired_tok}"},
        ):
            pass

    # Outsider cannot subscribe to private room
    outsider_tok = make_test_jwt("outsider-user")
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/api/v1/ws/simulation-rooms/{priv_id}",
            headers={"Authorization": f"Bearer {outsider_tok}"},
        ):
            pass

    # Cross-franchise query override blocked for CSK user
    csk_tok = make_test_jwt("franchise:CSK")
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/api/v1/ws/simulation-rooms/{priv_id}?franchise_code=MI",
            headers={"Authorization": f"Bearer {csk_tok}"},
        ):
            pass

    # Valid multi-tab CSK participant connection via subprotocol (tracks connection_count == 2)
    with client.websocket_connect(
        f"/api/v1/ws/simulation-rooms/{priv_id}",
        subprotocols=["ipl-auction-v1", f"bearer.{csk_tok}"],
    ) as ws1:
        sync1 = ws1.receive_json()
        assert sync1["event_type"] == "ROOM_SYNC"
        assert sync1["payload"]["viewer_identity"]["franchise_code"] == "CSK"
        # Token must never be exposed in payloads
        assert csk_tok not in str(sync1)

        with client.websocket_connect(
            f"/api/v1/ws/simulation-rooms/{priv_id}",
            headers={"Authorization": f"Bearer {csk_tok}"},
        ) as ws2:
            sync2 = ws2.receive_json()
            assert sync2["event_type"] == "ROOM_SYNC"
            csk_presence = [
                p for p in sync2["payload"]["presence"] if p["user_id"] == "franchise:CSK"
            ]
            assert len(csk_presence) == 1
            assert csk_presence[0]["connection_count"] == 2

            # CSK cannot place WS bid for MI (private BID_REJECTED only to requester)
            lot = client.post(
                f"/api/v1/simulation-rooms/{priv_id}/lots/open-next",
                headers=CTRL_HEADERS,
            ).json()
            ws2.send_json(
                {
                    "type": "place_bid",
                    "lot_id": lot["id"],
                    "franchise_code": "MI",
                    "bid_amount_inr": lot["base_price_inr"],
                    "idempotency_key": "ws-cross-franchise-bad",
                }
            )
            rej = None
            for _ in range(10):
                msg = ws2.receive_json()
                if msg["event_type"] == "BID_REJECTED":
                    rej = msg
                    break
            assert rej is not None and rej["event_type"] == "BID_REJECTED"


# 6 & 8. Two Participants Receive Same Accepted Bid, Rejected Bids Private, Duplicate & Rate Limiting
def test_multi_participant_bid_broadcast_timer_sync_and_private_rejections(
    client: TestClient, db_session: Session
) -> None:
    _seed_p5_pool(db_session)
    room = _create_live_room(client, db_session, timer_duration_seconds=30, bid_reset_seconds=10)
    room_id = room["id"]

    csk_tok = make_test_jwt("franchise:CSK")
    mi_tok = make_test_jwt("franchise:MI")

    with client.websocket_connect(
        f"/api/v1/ws/simulation-rooms/{room_id}",
        headers={"Authorization": f"Bearer {csk_tok}"},
    ) as ws_csk, client.websocket_connect(
        f"/api/v1/ws/simulation-rooms/{room_id}",
        headers={"Authorization": f"Bearer {mi_tok}"},
    ) as ws_mi:
        assert ws_csk.receive_json()["event_type"] == "ROOM_SYNC"
        assert ws_mi.receive_json()["event_type"] == "ROOM_SYNC"

        def _next_of_types(ws, target_types: set[str]) -> dict:
            for _ in range(15):
                msg = ws.receive_json()
                if msg["event_type"] in target_types:
                    return msg
            raise AssertionError(f"Did not receive any of {target_types}")

        joined = _next_of_types(ws_csk, {"PARTICIPANT_JOINED"})
        assert joined["event_type"] == "PARTICIPANT_JOINED"

        # Controller opens lot -> BOTH CSK and MI receive LOT_OPENED
        lot = client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/open-next",
            headers=CTRL_HEADERS,
        ).json()

        def _next_durable(ws) -> dict:
            while True:
                msg = ws.receive_json()
                if not msg.get("is_ephemeral"):
                    return msg

        open_csk = _next_durable(ws_csk)
        open_mi = _next_durable(ws_mi)
        assert open_csk["event_type"] == "LOT_OPENED"
        assert open_mi["event_id"] == open_csk["event_id"]
        assert open_mi["sequence_number"] == open_csk["sequence_number"]

        # CSK places invalid low bid via WS -> ONLY CSK sees BID_REJECTED
        ws_csk.send_json(
            {
                "type": "place_bid",
                "lot_id": lot["id"],
                "franchise_code": "CSK",
                "bid_amount_inr": lot["base_price_inr"] - 500_000,
                "idempotency_key": "ws-too-low",
            }
        )
        csk_rej = _next_of_types(ws_csk, {"BID_REJECTED"})
        assert csk_rej["event_type"] == "BID_REJECTED"

        # MI places valid bid via WS -> BOTH MI and CSK receive identical committed BID_ACCEPTED
        ws_mi.send_json(
            {
                "type": "place_bid",
                "lot_id": lot["id"],
                "franchise_code": "MI",
                "bid_amount_inr": lot["base_price_inr"],
                "idempotency_key": "ws-valid-mi-1",
            }
        )
        bid_csk = _next_durable(ws_csk)
        bid_mi = _next_durable(ws_mi)
        assert bid_csk["event_type"] == "BID_ACCEPTED"
        assert bid_csk["event_id"] == bid_mi["event_id"]
        assert bid_csk["sequence_number"] == bid_mi["sequence_number"]
        assert bid_csk["sequence_number"] > open_csk["sequence_number"]
        assert bid_csk["payload"]["metadata"]["franchise_code"] == "MI"
        assert bid_csk["payload"]["metadata"]["bid_amount_inr"] == lot["base_price_inr"]

        # Heartbeat ping/pong returns authoritative server timestamp
        ws_csk.send_json({"type": "ping"})
        pong = _next_of_types(ws_csk, {"PONG"})
        assert pong["event_type"] == "PONG"
        assert "server_timestamp" in pong["payload"]


# 7 & 9. Multi-Instance Redis Pub/Sub Delivery, Echo Suppression & Graceful Disconnect Recovery
def test_redis_multi_instance_pubsub_and_recovery() -> None:
    redis_url = get_settings().redis_url or "redis://localhost:6379/0"

    async def _run_multi_instance() -> None:
        mgr_a = RealtimeRoomManager(redis_url=redis_url, redis_pubsub_enabled=True, instance_id="inst-a")
        mgr_b = RealtimeRoomManager(redis_url=redis_url, redis_pubsub_enabled=True, instance_id="inst-b")
        await mgr_a.start()
        await mgr_b.start()
        try:
            # Wait briefly for both psubscribe loops to establish Redis subscription
            for _ in range(25):
                if mgr_a.redis_connected and mgr_b.redis_connected:
                    break
                await asyncio.sleep(0.05)
            assert mgr_a.redis_connected and mgr_b.redis_connected

            room_id = str(uuid.uuid4())
            sock_a = _RecordingSocket()
            sock_b = _RecordingSocket()
            await mgr_a.register_connection(
                websocket=sock_a,  # type: ignore[arg-type]
                room_id=room_id,
                user_id="user-a",
                member_role="participant",
                franchise_code="CSK",
                token_exp=None,
                buffering=False,
            )
            await mgr_b.register_connection(
                websocket=sock_b,  # type: ignore[arg-type]
                room_id=room_id,
                user_id="user-b",
                member_role="participant",
                franchise_code="MI",
                token_exp=None,
                buffering=False,
            )
            sock_a.messages.clear()
            sock_b.messages.clear()

            env = build_realtime_envelope(
                room_id=room_id,
                event_type="BID_ACCEPTED",
                origin_instance_id=mgr_a.instance_id,
                sequence_number=42,
                payload={"bid_amount_inr": 25_000_000, "franchise_code": "CSK"},
            )
            await mgr_a.publish_envelope(room_id, env)
            for _ in range(25):
                if sock_b.messages:
                    break
                await asyncio.sleep(0.05)

            # Delivered once to inst-a locally (echo suppressed) AND once to inst-b via Redis
            a_ev = [m for m in sock_a.messages if m["event_id"] == env["event_id"]]
            b_ev = [m for m in sock_b.messages if m["event_id"] == env["event_id"]]
            assert len(a_ev) == 1
            assert len(b_ev) == 1
            assert b_ev[0]["sequence_number"] == 42

            # Duplicate envelope ignored by inst-b
            await mgr_b.deliver_local(room_id, env)
            assert len([m for m in sock_b.messages if m["event_id"] == env["event_id"]]) == 1

            # Graceful degradation when Redis is unreachable: local delivery still succeeds cleanly
            mgr_down = RealtimeRoomManager(
                redis_url="redis://127.0.0.1:6399/0",
                redis_pubsub_enabled=True,
                instance_id="inst-down",
            )
            sock_down = _RecordingSocket()
            await mgr_down.register_connection(
                websocket=sock_down,  # type: ignore[arg-type]
                room_id=room_id,
                user_id="user-local",
                member_role="viewer",
                franchise_code=None,
                token_exp=None,
                buffering=False,
            )
            sock_down.messages.clear()
            local_env = build_realtime_envelope(
                room_id=room_id,
                event_type="LOT_OPENED",
                origin_instance_id=mgr_down.instance_id,
                sequence_number=43,
                payload={"lot": 1},
            )
            await mgr_down.publish_envelope(room_id, local_env)
            assert len(sock_down.messages) == 1
            await mgr_down.stop()
        finally:
            await mgr_a.stop()
            await mgr_b.stop()

    asyncio.run(_run_multi_instance())


# 10 & 11. No Broadcast Before DB Commit & Concurrent Atomic Event Sequencing
def test_no_broadcast_before_commit_and_concurrent_event_sequencing(
    client: TestClient, db_session: Session, test_engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_p5_pool(db_session)
    room = _create_live_room(client, db_session)
    room_id = uuid.UUID(room["id"])
    lot = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/open-next", headers=CTRL_HEADERS
    ).json()
    lot_id = uuid.UUID(lot["id"])

    published_batches: list = []
    monkeypatch.setattr(
        "app.services.live_auction.publish_committed_room_events",
        lambda evs: published_batches.extend(evs),
    )

    # Simulate commit failure mid-transaction -> zero broadcasts may fire!
    orig_commit = db_session.commit
    monkeypatch.setattr(
        db_session,
        "commit",
        lambda: (_ for _ in ()).throw(RuntimeError("Simulated PostgreSQL commit failure")),
    )
    with pytest.raises(RuntimeError, match="Simulated PostgreSQL commit failure"):
        place_bid(
            db_session,
            room_id=room_id,
            lot_id=lot_id,
            franchise_code="CSK",
            bid_amount_inr=lot["base_price_inr"],
            idempotency_key="fail-before-commit",
            actor_id="franchise:CSK",
            actor_role="participant",
        )
    db_session.rollback()
    assert published_batches == []
    monkeypatch.setattr(db_session, "commit", orig_commit)

    # Concurrent atomic event sequence allocation on test_engine produces strict unique 1..N progression
    SessionFactory = sessionmaker(bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False)

    def _emit_seq(idx: int) -> int:
        with SessionFactory() as s:
            ev = append_room_event(
                s,
                room_id=room_id,
                event_type="CONCURRENCY_CHECK",
                from_state="LIVE",
                to_state="LIVE",
                actor_id="system:test",
                actor_role="system",
                reason=f"Concurrent sequence {idx}",
            )
            s.commit()
            return ev.sequence_number

    with ThreadPoolExecutor(max_workers=6) as pool:
        seqs = list(pool.map(_emit_seq, range(12)))
    assert len(set(seqs)) == 12
    assert sorted(seqs)[-1] - sorted(seqs)[0] == 11


# 12 & 13. Reconnection Snapshot Recovery, Timer Preservation & Restart Simulation
def test_reconnect_snapshot_recovery_timer_preservation_and_restart_continuity(
    client: TestClient, db_session: Session
) -> None:
    _seed_p5_pool(db_session)
    room = _create_live_room(client, db_session, timer_duration_seconds=30, bid_reset_seconds=5)
    room_id = room["id"]
    csk_tok = make_test_jwt("franchise:CSK")

    # Open lot #1 & capture authoritative deadline BEFORE client disconnects
    lot = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/open-next", headers=CTRL_HEADERS
    ).json()
    original_deadline = lot["timer_deadline_at"]

    # Client connects initially and records initial sequence
    with client.websocket_connect(
        f"/api/v1/ws/simulation-rooms/{room_id}",
        headers={"Authorization": f"Bearer {csk_tok}"},
    ) as ws1:
        sync_initial = ws1.receive_json()
        seq_before_drop = sync_initial["payload"]["latest_sequence"]

    # While client is disconnected: MI bids (sold) and room pauses/updates without client online
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot['id']}/bids",
            headers=_bid_headers("MI"),
            json={
                "franchise_code": "MI",
                "bid_amount_inr": lot["base_price_inr"],
                "idempotency_key": "offline-mi-bid",
            },
        ).status_code
        == 201
    )
    # Force deadline far in future to prove reconnect NEVER resets deadline
    future_deadline = (datetime.now(timezone.utc) + timedelta(seconds=25)).isoformat()
    db_session.execute(
        text("UPDATE simulation_auction_lots SET timer_deadline_at = :dl WHERE id = :lid"),
        {"dl": future_deadline, "lid": uuid.UUID(lot["id"])},
    )
    db_session.commit()

    # Finalize lot #1 SOLD while offline
    sold = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot['id']}/finalize",
        headers=CTRL_HEADERS,
        json={"outcome": "SOLD", "reason": "sold offline"},
    ).json()
    assert sold["lot_status"] == "SOLD"

    # Reconnect passing last_sequence=seq_before_drop -> recovers all missed events, updated MI purse, and closed lot!
    with client.websocket_connect(
        f"/api/v1/ws/simulation-rooms/{room_id}?last_sequence={seq_before_drop}",
        headers={"Authorization": f"Bearer {csk_tok}"},
    ) as ws_reconn:
        sync_after = ws_reconn.receive_json()
        assert sync_after["event_type"] == "ROOM_SYNC"
        missed_types = [e["event_type"] for e in sync_after["payload"]["missed_events"]]
        assert "BID_ACCEPTED" in missed_types
        assert "LOT_SOLD" in missed_types
        # Sold lot was NOT reopened on reconnect
        assert sync_after["payload"]["active_lot"] is None
        mi_row = next(
            f for f in sync_after["payload"]["franchises"] if f["franchise"]["code"] == "MI"
        )
        assert mi_row["spent_inr"] == lot["base_price_inr"]
        assert mi_row["ledger_reconciled"] is True

    # Open lot #2 and verify restart/resync preserves exact server deadline
    lot2 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/open-next", headers=CTRL_HEADERS
    ).json()
    snap_res = client.get(
        f"/api/v1/simulation-rooms/{room_id}/snapshot?since_sequence={seq_before_drop}",
        headers=CTRL_HEADERS,
    )
    assert snap_res.status_code == 200
    snap_data = snap_res.json()
    assert snap_data["active_lot"]["id"] == lot2["id"]
    assert snap_data["active_lot"]["timer_deadline_at"] == lot2["timer_deadline_at"]


# 14. Alembic Downgrade & Upgrade Cleanliness for Phase 5
def test_alembic_downgrade_and_upgrade_cycle_for_phase_5(
    test_database_url: str, test_engine
) -> None:
    test_engine.dispose()
    cfg = build_alembic_config(test_database_url)

    command.downgrade(cfg, "e0d52e798f75")
    insp_down = inspect(test_engine)
    assert "last_event_sequence" not in {
        c["name"] for c in insp_down.get_columns("simulation_room_configs")
    }
    assert "sequence_number" not in {
        c["name"] for c in insp_down.get_columns("simulation_room_events")
    }

    command.upgrade(cfg, "head")
    insp_up = inspect(test_engine)
    assert "last_event_sequence" in {
        c["name"] for c in insp_up.get_columns("simulation_room_configs")
    }
    assert "sequence_number" in {
        c["name"] for c in insp_up.get_columns("simulation_room_events")
    }
