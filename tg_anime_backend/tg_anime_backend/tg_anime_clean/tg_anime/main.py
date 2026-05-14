"""Process entry point: starts the proxy and the scheduler in one event loop."""
from __future__ import annotations

import asyncio
import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

import uvicorn

from . import db
from .config import load_config
from .scheduler import start_scheduler
from .tg_client import get_client

log = logging.getLogger(__name__)


def setup_logging(cfg) -> None:
    level = getattr(logging, cfg.logging.level.upper(), logging.INFO)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    log_dir = Path(cfg.paths.log_dir)
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = TimedRotatingFileHandler(
            log_dir / "tg_anime.log",
            when="midnight", backupCount=7, encoding="utf-8",
        )
        handlers.append(fh)
    except Exception as exc:  # noqa: BLE001 — fall back to console-only
        print(f"WARN: could not init file log: {exc}")

    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


async def _main() -> None:
    cfg = load_config()
    setup_logging(cfg)
    db.init(cfg.paths.db_path)
    await get_client(cfg)
    start_scheduler(cfg)

    config = uvicorn.Config(
        "tg_anime.proxy:app",
        host=cfg.proxy.host,
        port=int(cfg.proxy.port),
        loop="asyncio",
        log_level=cfg.logging.level.lower(),
    )
    server = uvicorn.Server(config)
    await server.serve()


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
