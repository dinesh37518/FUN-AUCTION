import asyncio
from contextlib import suppress
import logging

from app.config import get_settings
from app.realtime.publisher import get_outbox_session_factory
from app.services.auction_analysis import (
    process_pending_analysis_runs,
    set_analysis_wakeup_callback,
)

logger = logging.getLogger(__name__)


class AuctionAnalysisWorker:
    """Managed asyncio worker draining pending post-completion auction analyses safely."""

    def __init__(self, poll_interval_seconds: float = 1.5) -> None:
        self.poll_interval_seconds = max(0.25, float(poll_interval_seconds))
        self._stop_event = asyncio.Event()
        self._wakeup_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def wake(self) -> None:
        self._wakeup_event.set()

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        set_analysis_wakeup_callback(self.wake)
        self._task = asyncio.create_task(self._run_loop(), name="auction-analysis-worker")
        logger.info("AuctionAnalysisWorker started (interval=%.2fs)", self.poll_interval_seconds)

    async def stop(self) -> None:
        self._stop_event.set()
        self._wakeup_event.set()
        set_analysis_wakeup_callback(None)
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        logger.info("AuctionAnalysisWorker stopped cleanly")

    def run_once(self) -> int:
        session_factory = get_outbox_session_factory()
        with session_factory() as db:
            processed = process_pending_analysis_runs(db, session_factory=session_factory)
            return len(processed)

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                count = await asyncio.to_thread(self.run_once)
                if count > 0:
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("AuctionAnalysisWorker sweep failed; will retry on next tick")
            self._wakeup_event.clear()
            try:
                await asyncio.wait_for(
                    self._wakeup_event.wait(),
                    timeout=self.poll_interval_seconds,
                )
            except TimeoutError:
                continue


def create_analysis_worker_from_settings() -> AuctionAnalysisWorker:
    settings = get_settings()
    return AuctionAnalysisWorker(
        poll_interval_seconds=settings.analysis_worker_interval_seconds
    )
