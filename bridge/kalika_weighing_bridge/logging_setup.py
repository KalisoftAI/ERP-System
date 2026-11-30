"""Console + rotating-file logging setup for the Bridge."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import LoggingConfig


def configure_logging(config: LoggingConfig, name: str = "kalika_bridge") -> logging.Logger:
    logger = logging.getLogger(name)
    level = getattr(logging, config.level, logging.INFO)
    logger.setLevel(level)
    logger.propagate = False
    # Avoid duplicate handlers when restarted in-process (tests/service recovery).
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(threadName)s %(name)s: %(message)s"
    )

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    logger.addHandler(console)

    directory: Path = config.directory
    directory.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        directory / "bridge.log", maxBytes=5 * 1024 * 1024,
        backupCount=5, encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    return logger
