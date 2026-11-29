import asyncio
from contextlib import suppress
import logging

from app.config import get_settings
from app.db.session import get_session_factory
from app.services.live_auction import process_due_lot_timeouts

logger = logging.getLogger(__name__)


class AuctionTimeoutWorker:
    """Managed DB-polling asyncio worker finalizing expired OPEN lots safely."""

    def __init__(self, interval_seconds: float = 2.0) -> None:
        self.interval_seconds = max(0.5, float(interval_seconds))
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="auction-timeout-worker")
        logger.info("AuctionTimeoutWorker started (interval=%.2fs)", self.interval_seconds)

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        logger.info("AuctionTimeoutWorker stopped cleanly")

    def run_once(self) -> int:
        """Execute a single timeout sweep using the pooled session factory."""
        session_factory = get_session_factory()
        with session_factory() as db:
            finalized = process_due_lot_timeouts(db)
            return len(finalized)

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                count = await asyncio.to_thread(self.run_once)
                if count:
                    logger.info("AuctionTimeoutWorker finalized %d expired lot(s)", count)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("AuctionTimeoutWorker sweep failed; will retry on next tick")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds)
            except TimeoutError:
                continue


def create_timeout_worker_from_settings() -> AuctionTimeoutWorker:
    settings = get_settings()
    return AuctionTimeoutWorker(interval_seconds=settings.timeout_worker_interval_seconds)
