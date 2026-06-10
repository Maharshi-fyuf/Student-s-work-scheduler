from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone

import config
from assistant_service import run_sync_cycle
from database import connect, init_db, set_app_state


logger = logging.getLogger(__name__)
SCHEDULER_INTERVAL_MINUTES = 60


class BackgroundSyncScheduler:
    def __init__(self, interval_minutes: int = SCHEDULER_INTERVAL_MINUTES) -> None:
        self.interval = timedelta(minutes=interval_minutes)
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()
        self._running = False
        self.next_run_at: datetime | None = None

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
        self.schedule_next()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            if self._timer:
                self._timer.cancel()
                self._timer = None

    def schedule_next(self) -> datetime:
        self.next_run_at = datetime.now(timezone.utc) + self.interval
        self._timer = threading.Timer(self.interval.total_seconds(), self.run_once)
        self._timer.daemon = True
        self._timer.start()
        return self.next_run_at

    def run_once(self):
        try:
            conn = connect(config.DATABASE_PATH)
            init_db(conn)
            result = run_sync_cycle(conn)
            next_run = datetime.now(timezone.utc) + self.interval
            set_app_state(conn, "next_scheduled_sync", next_run.isoformat())
            conn.close()
            logger.info("Background sync processed %s email(s)", result.processed)
        except Exception:
            logger.exception("Background sync cycle failed")
        finally:
            with self._lock:
                should_continue = self._running
            if should_continue:
                self.schedule_next()


def get_scheduler() -> BackgroundSyncScheduler:
    if "scheduler" not in globals():
        globals()["scheduler"] = BackgroundSyncScheduler()
    return globals()["scheduler"]
