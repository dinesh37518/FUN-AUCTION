from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Callable
import uuid

from sqlalchemy import select, text
from sqlalchemy.orm import Session, joinedload

from app.db.session import get_session_factory
from app.models.live_auction import SimulationEventOutbox, SimulationRoomEvent
from app.realtime.events import build_realtime_envelope
from app.realtime.manager import get_realtime_manager

logger = logging.getLogger(__name__)

_outbox_session_factory_override: Callable[[], Session] | None = None


def set_outbox_session_factory(factory: Callable[[], Session] | None) -> None:
    """Optional test override so post-commit outbox sweeps bind cleanly to the test DB."""
    global _outbox_session_factory_override
    _outbox_session_factory_override = factory


def get_outbox_session_factory() -> Callable[[], Session]:
    return _outbox_session_factory_override or get_session_factory()


def append_room_event(
    db: Session,
    *,
    room_id: uuid.UUID,
    event_type: str,
    from_state: str | None,
    to_state: str | None,
    actor_id: str,
    actor_role: str,
    reason: str,
    metadata_json: dict[str, Any] | None = None,
) -> SimulationRoomEvent:
    """Persist an immutable SimulationRoomEvent and its transactional outbox entry atomically."""
    seq = db.execute(
        text(
            "UPDATE simulation_room_configs "
            "SET last_event_sequence = last_event_sequence + 1 "
            "WHERE id = :rid "
            "RETURNING last_event_sequence"
        ),
        {"rid": room_id},
    ).scalar_one()

    ev = SimulationRoomEvent(
        id=uuid.uuid4(),
        room_config_id=room_id,
        sequence_number=int(seq),
        event_type=event_type,
        from_state=from_state,
        to_state=to_state,
        actor_id=actor_id,
        actor_role=actor_role,
        reason=reason,
        metadata_json=metadata_json or {},
    )
    db.add(ev)
    db.flush()

    outbox = SimulationEventOutbox(
        id=ev.id,
        event_id=ev.id,
        room_config_id=room_id,
        sequence_number=ev.sequence_number,
        status="PENDING",
        attempts=0,
    )
    db.add(outbox)
    db.flush()
    return ev


def build_envelope_from_room_event(
    ev: SimulationRoomEvent,
    *,
    origin_instance_id: str,
) -> dict[str, Any]:
    return build_realtime_envelope(
        room_id=ev.room_config_id,
        event_id=ev.id,
        event_type=ev.event_type,
        sequence_number=ev.sequence_number,
        is_ephemeral=False,
        server_timestamp=ev.created_at,
        origin_instance_id=origin_instance_id,
        payload={
            "from_state": ev.from_state,
            "to_state": ev.to_state,
            "actor_role": ev.actor_role,
            "reason": ev.reason,
            "metadata": ev.metadata_json,
        },
    )


def _deliver_outbox_rows(
    db: Session,
    rows: list[SimulationEventOutbox],
    *,
    abort_after_publish_for_test: bool = False,
) -> int:
    if not rows:
        return 0
    manager = get_realtime_manager()
    now = datetime.now(timezone.utc)
    delivered_count = 0

    for row in rows:
        ev = row.event
        if ev is None:
            row.status = "DELIVERED"
            row.delivered_at = now
            continue
        envelope = build_envelope_from_room_event(ev, origin_instance_id=manager.instance_id)
        ok = manager.publish_to_redis_sync(ev.room_config_id, envelope, channel_kind="events")
        if abort_after_publish_for_test:
            raise RuntimeError("Simulated worker crash after Redis publish before outbox ack")
        row.attempts += 1
        if ok:
            row.status = "DELIVERED"
            row.delivered_at = now
            row.last_error = None
            delivered_count += 1
        else:
            backoff_s = min(30, 2 ** min(row.attempts, 5))
            row.next_attempt_at = now + timedelta(seconds=backoff_s)
            row.last_error = "Redis Pub/Sub publish unavailable"
    return delivered_count


def drain_outbox_batch(
    db: Session,
    *,
    batch_limit: int = 50,
    event_ids: list[uuid.UUID] | None = None,
    now_override: datetime | None = None,
    abort_after_publish_for_test: bool = False,
    ignore_backoff: bool = False,
) -> int:
    """Claim pending transactional outbox entries via FOR UPDATE SKIP LOCKED and publish them."""
    now = now_override or datetime.now(timezone.utc)
    stmt = (
        select(SimulationEventOutbox)
        .options(joinedload(SimulationEventOutbox.event))
        .where(SimulationEventOutbox.status == "PENDING")
    )
    if event_ids is not None:
        if not event_ids:
            return 0
        stmt = stmt.where(SimulationEventOutbox.event_id.in_(event_ids))
    elif not ignore_backoff:
        stmt = stmt.where(SimulationEventOutbox.next_attempt_at <= now)

    rows = (
        db.scalars(
            stmt.order_by(SimulationEventOutbox.sequence_number.asc())
            .limit(batch_limit)
            .with_for_update(of=SimulationEventOutbox, skip_locked=True)
        )
        .unique()
        .all()
    )
    if not rows:
        return 0
    delivered = _deliver_outbox_rows(
        db,
        list(rows),
        abort_after_publish_for_test=abort_after_publish_for_test,
    )
    db.commit()
    return delivered


def publish_committed_room_events(events: list[SimulationRoomEvent]) -> None:
    """Fast-path immediate post-commit outbox claim & Redis publish; leaves PENDING for retries on outage."""
    if not events:
        return
    event_ids = [ev.id for ev in events]
    factory = get_outbox_session_factory()
    try:
        with factory() as db:
            drain_outbox_batch(db, batch_limit=len(event_ids) + 10, event_ids=event_ids)
    except Exception as exc:
        logger.warning("Immediate outbox publish skipped (%s); OutboxPublisherWorker will retry", exc)
