"""APScheduler wrapper that runs ``indexer.run`` periodically."""
from __future__ import annotations

import logging
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from . import indexer

log = logging.getLogger(__name__)


def start_scheduler(cfg) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler()
    minutes = int(cfg.indexer.interval_minutes)

    async def _job() -> None:
        try:
            result = await indexer.run(cfg=cfg)
            log.info("scheduled scan complete: %s", result)
        except Exception as exc:  # noqa: BLE001 — never let scheduler die
            log.exception("scheduled scan failed: %s", exc)

    scheduler.add_job(
        _job,
        "interval",
        minutes=minutes,
        next_run_time=datetime.now(),
        max_instances=1,
        coalesce=True,
        id="indexer.run",
    )
    scheduler.start()
    log.info("Scheduler started: every %d minute(s)", minutes)
    return scheduler


__all__ = ["start_scheduler"]
