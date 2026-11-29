import asyncio
from contextlib import suppress
import logging

from app.config import get_settings
from app.realtime import get_realtime_manager
from app.realtime.publisher import drain_outbox_batch, get_outbox_session_factory

logger = logging.getLogger(__name__)


class OutboxPublisherWorker:
    """Background worker reliably draining simulation_event_outbox to Redis Pub/Sub."""

    def __init__(self, poll_interval_seconds: float = 1.0, batch_limit: int = 50) -> None:
        self.poll_interval_seconds = max(0.1, float(poll_interval_seconds))
        self.batch_limit = max(1, int(batch_limit))
        self._stop_event = asyncio.Event()
        self._wakeup_event = asyncio.Event()
        self._reset_backoff_on_wake = False
        self._task: asyncio.Task[None] | None = None

    def wake(self, *, reset_backoff: bool = False) -> None:
        if reset_backoff:
            self._reset_backoff_on_wake = True
        self._wakeup_event.set()

    def wake_after_recovery(self) -> None:
        self.wake(reset_backoff=True)

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        get_realtime_manager().set_outbox_wakeup_callback(self.wake_after_recovery)
        self._task = asyncio.create_task(self._run_loop(), name="outbox-publisher-worker")
        logger.info("OutboxPublisherWorker started (interval=%.2fs)", self.poll_interval_seconds)

    async def stop(self) -> None:
        self._stop_event.set()
        self._wakeup_event.set()
        get_realtime_manager().set_outbox_wakeup_callback(None)
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        logger.info("OutboxPublisherWorker stopped cleanly")

    def run_once(self, *, ignore_backoff: bool = False) -> int:
        session_factory = get_outbox_session_factory()
        with session_factory() as db:
            return drain_outbox_batch(
                db,
                batch_limit=self.batch_limit,
                ignore_backoff=ignore_backoff,
            )

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                ignore_backoff = self._reset_backoff_on_wake
                self._reset_backoff_on_wake = False
                count = await asyncio.to_thread(self.run_once, ignore_backoff=ignore_backoff)
                if count > 0:
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("OutboxPublisherWorker sweep error; will retry")
            self._wakeup_event.clear()
            try:
                await asyncio.wait_for(
                    self._wakeup_event.wait(),
                    timeout=self.poll_interval_seconds,
                )
            except TimeoutError:
                continue


def create_outbox_worker_from_settings() -> OutboxPublisherWorker:
    settings = get_settings()
    return OutboxPublisherWorker(poll_interval_seconds=settings.outbox_poll_interval_seconds)
