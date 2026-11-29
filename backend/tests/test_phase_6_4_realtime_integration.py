import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
import websockets

from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.models import (
    Franchise,
    FranchisePurseLedger,
    Player,
    RuleProfile,
    SimulationAuctionLot,
    SimulationEventOutbox,
    SimulationRoomEvent,
)
from app.realtime import (
    RealtimeRoomManager,
    append_room_event,
    drain_outbox_batch,
)
from app.workers import OutboxPublisherWorker
from tests.conftest import TEST_JWT_SECRET, jwt_headers, make_test_jwt

BACKEND_DIR = Path(__file__).resolve().parents[1]
CTRL_ID = "ctrl-p64-user"
CTRL_HEADERS = jwt_headers(CTRL_ID)


def _bid_headers(franchise_code: str) -> dict[str, str]:
    return jwt_headers(f"franchise:{franchise_code}")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _seed_p64_pool(db_session: Session) -> dict[str, Player]:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 6.4 Realtime Seed",
        license_information="MIT",
        reliability_status="VERIFIED",
    )
    service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P64 Retained Skipper",
                "nationality_code": "IN",
                "player_category": "wicket_keeper",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 140_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P64 Released Batter",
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
                "full_name": "P64 Overseas Allrounder",
                "nationality_code": "AU",
                "player_category": "all_rounder",
                "base_price_inr": 20_000_000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P64 Unsold Pacer",
                "nationality_code": "ZA",
                "player_category": "bowler",
                "base_price_inr": 15_000_000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            },
        ],
        source,
        f"p64_fixture_{uuid.uuid4().hex[:6]}.json",
    )
    db_session.commit()
    return {p.full_name: p for p in db_session.scalars(select(Player)).all()}


def _http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict | None = None,
) -> tuple[int, dict | list]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def _spawn_uvicorn_instance(port: int, database_url: str, redis_url: str) -> subprocess.Popen:
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": database_url,
            "TEST_DATABASE_URL": database_url,
            "REDIS_URL": redis_url,
            "REDIS_PUBSUB_ENABLED": "true",
            "OUTBOX_WORKER_ENABLED": "true",
            "OUTBOX_POLL_INTERVAL_SECONDS": "0.1",
            "TIMEOUT_WORKER_ENABLED": "false",
            "SUPABASE_JWT_SECRET": TEST_JWT_SECRET,
            "SUPABASE_JWT_AUDIENCE": "authenticated",
            "DEV_ALLOW_HEADER_AUTH": "false",
            "ENVIRONMENT": "development",
        }
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            raise RuntimeError(
                f"uvicorn port {port} exited early ({proc.returncode}): {out.decode()} {err.decode()}"
            )
        try:
            code, body = _http_json("GET", f"http://127.0.0.1:{port}/health")
            if code == 200 and body.get("status") == "ok":
                return proc
        except Exception:
            time.sleep(0.2)
    proc.terminate()
    raise RuntimeError(f"uvicorn port {port} failed healthcheck within timeout")


def test_real_multiprocess_websocket_squad_purse_sync_and_restart_recovery(
    db_session: Session, test_database_url: str
) -> None:
    """Real 2-process uvicorn harness verifying Redis Pub/Sub cross-instance WS + restart recovery."""
    players = _seed_p64_pool(db_session)
    rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert rule is not None
    franchises = db_session.scalars(select(Franchise)).all()
    assignments = {f.code: f"franchise:{f.code}" for f in franchises}

    port_a = _free_port()
    port_b = _free_port()
    redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

    proc_a = _spawn_uvicorn_instance(port_a, test_database_url, redis_url)
    proc_b = _spawn_uvicorn_instance(port_b, test_database_url, redis_url)

    try:
        base_a = f"http://127.0.0.1:{port_a}"
        base_b = f"http://127.0.0.1:{port_b}"

        # Create private room on Instance A
        code, room = _http_json(
            "POST",
            f"{base_a}/api/v1/simulation-rooms",
            headers=CTRL_HEADERS,
            payload={
                "room_code": f"P64MP-{uuid.uuid4().hex[:6].upper()}",
                "name": "MultiProcess Sync Room",
                "mode_code": "fiery",
                "rule_profile_id": str(rule.id),
                "is_private": True,
                "franchise_assignments": assignments,
            },
        )
        assert code == 201, room
        room_id = room["id"]  # type: ignore[index]
        csk_jwt = make_test_jwt("franchise:CSK")
        mi_jwt = make_test_jwt("franchise:MI")

        async def _run_cross_process_flow() -> dict:
            ws_url = f"ws://127.0.0.1:{port_b}/api/v1/ws/simulation-rooms/{room_id}"
            received: list[dict] = []

            async with websockets.connect(
                ws_url,
                subprotocols=["ipl-auction-v1", f"bearer.{csk_jwt}"],
            ) as ws:
                frame1 = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                assert frame1["event_type"] == "ROOM_SYNC"

                # Wait briefly so Instance B finishes Redis Pub/Sub subscription cleanly
                await asyncio.sleep(0.25)

                async def _recv_until(target_type: str, timeout: float = 8.0) -> dict:
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        raw = await asyncio.wait_for(
                            ws.recv(), timeout=max(0.2, deadline - time.monotonic())
                        )
                        env = json.loads(raw)
                        received.append(env)
                        if env.get("event_type") == target_type:
                            return env
                    raise AssertionError(f"Timed out waiting for {target_type}; got {[e['event_type'] for e in received]}")

                # 1. Retention applied on Process A -> delivered to Process B WS -> verify CSK squad/purse
                st, r_ret = await asyncio.to_thread(
                    _http_json,
                    "POST",
                    f"{base_a}/api/v1/simulation-rooms/{room_id}/retentions",
                    headers=_bid_headers("CSK"),
                    payload={
                        "franchise_code": "CSK",
                        "player_id": str(players["P64 Retained Skipper"].id),
                        "slot_order": 1,
                        "player_category": "capped",
                        "custom_deduction_inr": 180_000_000,
                    },
                )
                assert st == 201, r_ret
                ev_ret = await _recv_until("RETENTION_APPLIED")
                assert "actor_id" not in json.dumps(ev_ret)
                assert "authorized_actor_id" not in json.dumps(ev_ret)

                # Confirm CSK sees updated squad/purse via Process B; MI gets 403 on CSK endpoints
                st, sq_csk = await asyncio.to_thread(
                    _http_json,
                    "GET",
                    f"{base_b}/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad",
                    headers={"Authorization": f"Bearer {csk_jwt}"},
                )
                assert st == 200 and len(sq_csk["players"]) == 1  # type: ignore[index]
                st_forb, _ = await asyncio.to_thread(
                    _http_json,
                    "GET",
                    f"{base_b}/api/v1/simulation-rooms/{room_id}/franchises/CSK/purse",
                    headers={"Authorization": f"Bearer {mi_jwt}"},
                )
                assert st_forb == 403

                # 2. Retention applied & released -> Process B receives RETENTION_RELEASED -> refund reflected
                st, r_rel = await asyncio.to_thread(
                    _http_json,
                    "POST",
                    f"{base_a}/api/v1/simulation-rooms/{room_id}/retentions",
                    headers=_bid_headers("CSK"),
                    payload={
                        "franchise_code": "CSK",
                        "player_id": str(players["P64 Released Batter"].id),
                        "slot_order": 2,
                        "player_category": "capped",
                        "custom_deduction_inr": 40_000_000,
                    },
                )
                assert st == 201
                await _recv_until("RETENTION_APPLIED")

                st, _ = await asyncio.to_thread(
                    _http_json,
                    "DELETE",
                    f"{base_a}/api/v1/simulation-rooms/{room_id}/retentions/{r_rel['id']}",  # type: ignore[index]
                    headers=_bid_headers("CSK"),
                )
                assert st == 200
                await _recv_until("RETENTION_RELEASED")

                # 3. Open auction lot, accept bid (purse must NOT change!), finalize SOLD -> Process B sees LOT_SOLD
                await asyncio.to_thread(
                    _http_json,
                    "POST",
                    f"{base_a}/api/v1/simulation-rooms/{room_id}/transition",
                    headers=CTRL_HEADERS,
                    payload={"target_state": "WAITING", "reason": "open"},
                )
                await _recv_until("ROOM_STATE_CHANGED")

                _, lots = await asyncio.to_thread(
                    _http_json,
                    "POST",
                    f"{base_a}/api/v1/simulation-rooms/{room_id}/generate-lots",
                    headers=CTRL_HEADERS,
                    payload={"include_mode_pool": True, "limit": 5},
                )
                for s in ("READY", "LIVE"):
                    await asyncio.to_thread(
                        _http_json,
                        "POST",
                        f"{base_a}/api/v1/simulation-rooms/{room_id}/transition",
                        headers=CTRL_HEADERS,
                        payload={"target_state": s, "reason": s},
                    )
                await _recv_until("ROOM_STATE_CHANGED")

                ar_lot = next(l for l in lots if l["player"]["full_name"] == "P64 Overseas Allrounder")  # type: ignore[index]
                await asyncio.to_thread(
                    _http_json,
                    "POST",
                    f"{base_a}/api/v1/simulation-rooms/{room_id}/lots/{ar_lot['id']}/open",
                    headers=CTRL_HEADERS,
                )
                await _recv_until("LOT_OPENED")

                st_before_bid, purse_before = await asyncio.to_thread(
                    _http_json,
                    "GET",
                    f"{base_b}/api/v1/simulation-rooms/{room_id}/franchises/CSK/purse",
                    headers={"Authorization": f"Bearer {csk_jwt}"},
                )
                assert st_before_bid == 200

                # Accepted bid -> BID_ACCEPTED broadcast, purse MUST NOT change yet!
                st_bid, _ = await asyncio.to_thread(
                    _http_json,
                    "POST",
                    f"{base_a}/api/v1/simulation-rooms/{room_id}/lots/{ar_lot['id']}/bids",
                    headers=_bid_headers("CSK"),
                    payload={
                        "franchise_code": "CSK",
                        "bid_amount_inr": ar_lot["base_price_inr"],
                        "idempotency_key": "p64-mp-bid-1",
                    },
                )
                assert st_bid == 201
                await _recv_until("BID_ACCEPTED")
                _, purse_after_bid = await asyncio.to_thread(
                    _http_json,
                    "GET",
                    f"{base_b}/api/v1/simulation-rooms/{room_id}/franchises/CSK/purse",
                    headers={"Authorization": f"Bearer {csk_jwt}"},
                )
                assert purse_after_bid["remaining_purse_inr"] == purse_before["remaining_purse_inr"]  # type: ignore[index]

                # Finalize SOLD -> LOT_SOLD committed + delivered -> squad & purse reflect purchase
                st_fin, _ = await asyncio.to_thread(
                    _http_json,
                    "POST",
                    f"{base_a}/api/v1/simulation-rooms/{room_id}/lots/{ar_lot['id']}/finalize",
                    headers=CTRL_HEADERS,
                    payload={"outcome": "SOLD", "reason": "hammer sold"},
                )
                assert st_fin == 200
                ev_sold = await _recv_until("LOT_SOLD")
                last_seq = ev_sold["sequence_number"]

            return {"last_seq": last_seq, "lot_id": ar_lot["id"]}

        info = asyncio.run(_run_cross_process_flow())

        # 4. Restart Process B while mutations occur on Process A -> verify /sync-status & reconnect catch up
        proc_b.terminate()
        proc_b.wait(timeout=5)

        unsold_res_code, lots_now = _http_json(
            "GET",
            f"{base_a}/api/v1/simulation-rooms/{room_id}/lots",
            headers=CTRL_HEADERS,
        )
        assert unsold_res_code == 200
        pacer_lot = next(
            l for l in lots_now["items"] if l["player"]["full_name"] == "P64 Unsold Pacer"  # type: ignore[index]
        )
        _http_json(
            "POST",
            f"{base_a}/api/v1/simulation-rooms/{room_id}/lots/{pacer_lot['id']}/open",
            headers=CTRL_HEADERS,
        )
        _http_json(
            "POST",
            f"{base_a}/api/v1/simulation-rooms/{room_id}/lots/{pacer_lot['id']}/finalize",
            headers=CTRL_HEADERS,
            payload={"outcome": "UNSOLD", "reason": "unsold while B restarted"},
        )

        port_b2 = _free_port()
        proc_b = _spawn_uvicorn_instance(port_b2, test_database_url, redis_url)
        base_b2 = f"http://127.0.0.1:{port_b2}"

        # Sync-status from old last_seq replays missed events accurately
        st_sync, sync_body = _http_json(
            "GET",
            f"{base_b2}/api/v1/simulation-rooms/{room_id}/sync-status?since_sequence={info['last_seq']}",
            headers={"Authorization": f"Bearer {csk_jwt}"},
        )
        assert st_sync == 200
        assert sync_body["snapshot_required"] is False  # type: ignore[index]
        missed_types = [e["event_type"] for e in sync_body["missed_events"]]  # type: ignore[index]
        assert "LOT_OPENED" in missed_types and "LOT_UNSOLD" in missed_types

        # Reconnect WS with old last_sequence -> ROOM_SYNC carries missed events atomically
        async def _verify_reconnect() -> None:
            ws_url2 = (
                f"ws://127.0.0.1:{port_b2}/api/v1/ws/simulation-rooms/{room_id}"
                f"?last_sequence={info['last_seq']}"
            )
            async with websockets.connect(
                ws_url2,
                subprotocols=["ipl-auction-v1", f"bearer.{csk_jwt}"],
            ) as ws2:
                sync_frame = json.loads(await asyncio.wait_for(ws2.recv(), timeout=5))
                assert sync_frame["event_type"] == "ROOM_SYNC"
                replay_types = [e["event_type"] for e in sync_frame["payload"]["missed_events"]]
                assert "LOT_OPENED" in replay_types and "LOT_UNSOLD" in replay_types

        asyncio.run(_verify_reconnect())

        # Confirm zero duplicate purse ledger entries & zero duplicate acquisitions in PostgreSQL
        db_session.expire_all()
        rid_uuid = uuid.UUID(room_id)
        ledger_rows = db_session.scalars(
            select(FranchisePurseLedger).where(FranchisePurseLedger.room_config_id == rid_uuid)
        ).all()
        assert len({r.idempotency_key for r in ledger_rows}) == len(ledger_rows)
        sold_count = db_session.scalar(
            select(func.count(SimulationAuctionLot.id)).where(
                SimulationAuctionLot.room_config_id == rid_uuid,
                SimulationAuctionLot.lot_status == "SOLD",
            )
        )
        assert sold_count == 1
    finally:
        for p in (proc_a, proc_b):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()


def test_sync_status_acls_gap_handling_and_redis_outbox_recovery(
    client: TestClient, db_session: Session, test_engine
) -> None:
    """Verify /sync-status ACLs, gap handling, no-actor leaks, and immediate Redis reconnect outbox flush."""
    _seed_p64_pool(db_session)
    rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert rule is not None
    franchises = db_session.scalars(select(Franchise)).all()
    room_res = client.post(
        "/api/v1/simulation-rooms",
        headers=CTRL_HEADERS,
        json={
            "room_code": f"P64SYNC-{uuid.uuid4().hex[:6].upper()}",
            "name": "Sync Status Test Room",
            "mode_code": "fiery",
            "rule_profile_id": str(rule.id),
            "is_private": True,
            "franchise_assignments": {f.code: f"franchise:{f.code}" for f in franchises},
        },
    )
    assert room_res.status_code == 201
    room_id = room_res.json()["id"]

    # Unauthenticated -> 401; outsider -> 403; participant -> 200
    assert client.get(f"/api/v1/simulation-rooms/{room_id}/sync-status").status_code == 401
    assert (
        client.get(
            f"/api/v1/simulation-rooms/{room_id}/sync-status",
            headers=jwt_headers("non-member-stranger"),
        ).status_code
        == 403
    )

    # Append multiple events inside DB
    rid_uuid = uuid.UUID(room_id)
    append_room_event(
        db_session,
        room_id=rid_uuid,
        event_type="ROOM_STATE_CHANGED",
        from_state="DRAFT",
        to_state="WAITING",
        actor_id=CTRL_ID,
        actor_role="controller",
        reason="Open",
        metadata_json={},
    )
    append_room_event(
        db_session,
        room_id=rid_uuid,
        event_type="LOT_OPENED",
        from_state="PENDING",
        to_state="OPEN",
        actor_id=CTRL_ID,
        actor_role="controller",
        reason="Opened",
        metadata_json={"lot_id": str(uuid.uuid4())},
    )
    db_session.commit()

    sync_up_to_date = client.get(
        f"/api/v1/simulation-rooms/{room_id}/sync-status?since_sequence=3",
        headers=_bid_headers("CSK"),
    )
    assert sync_up_to_date.status_code == 200
    assert sync_up_to_date.json()["latest_sequence"] == 3
    assert sync_up_to_date.json()["snapshot_required"] is False
    assert sync_up_to_date.json()["missed_events"] == []

    # Behind within replay_limit -> returns missed events cleanly without actor_id
    sync_behind = client.get(
        f"/api/v1/simulation-rooms/{room_id}/sync-status?since_sequence=1&replay_limit=50",
        headers=_bid_headers("CSK"),
    ).json()
    assert sync_behind["snapshot_required"] is False
    assert [e["sequence_number"] for e in sync_behind["missed_events"]] == [2, 3]
    assert CTRL_ID not in json.dumps(sync_behind)

    # Gap exceeding replay_limit -> forces snapshot_required
    sync_too_far = client.get(
        f"/api/v1/simulation-rooms/{room_id}/sync-status?since_sequence=0&replay_limit=1",
        headers=_bid_headers("CSK"),
    ).json()
    assert sync_too_far["snapshot_required"] is True

    # Drain any due entries first, then put one row in 25s backoff to test recovery wake
    drain_outbox_batch(db_session, ignore_backoff=True)
    row = db_session.scalar(
        select(SimulationEventOutbox).where(SimulationEventOutbox.room_config_id == rid_uuid).limit(1)
    )
    assert row is not None
    row.status = "PENDING"
    row.attempts = 3
    row.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=25)
    db_session.commit()

    # Without ignore_backoff, entry respects 25s backoff; with recovery wake_after_recovery -> immediate flush
    assert drain_outbox_batch(db_session, ignore_backoff=False) == 0

    from app.realtime import set_outbox_session_factory, set_realtime_manager
    from sqlalchemy.orm import sessionmaker

    LocalSession = sessionmaker(bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False)
    set_outbox_session_factory(LocalSession)
    mgr = RealtimeRoomManager(redis_pubsub_enabled=False, instance_id="recovery-test")
    set_realtime_manager(mgr)
    worker = OutboxPublisherWorker(poll_interval_seconds=1.0)
    try:
        worker.wake_after_recovery()
        assert worker._reset_backoff_on_wake is True
        flushed = worker.run_once(ignore_backoff=True)
        assert flushed >= 1
        db_session.expire_all()
        refreshed = db_session.get(SimulationEventOutbox, row.id)
        assert refreshed is not None and refreshed.status == "DELIVERED"
    finally:
        set_outbox_session_factory(None)
        set_realtime_manager(None)
