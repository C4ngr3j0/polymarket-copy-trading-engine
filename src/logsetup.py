"""Logging setup: timestamped console + rotating file in ./logs/agent.log."""
from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

_CONFIGURED = False


def get_logger(name: str = "copytrader") -> logging.Logger:
    global _CONFIGURED
    logger = logging.getLogger(name)
    if _CONFIGURED:
        return logger

    logger.setLevel(logging.INFO)
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    # Normal logs (INFO/WARNING) -> stdout; errors (ERROR/CRITICAL) -> stderr.
    # Under cron (`>> cron.log 2>> cron_error.log`) this keeps normal cycle output in
    # cron.log and only real errors in cron_error.log (so the Telegram alert, which
    # tails cron_error.log, surfaces actual failures rather than routine output).
    out = logging.StreamHandler(sys.stdout)
    out.setFormatter(fmt)
    out.addFilter(lambda record: record.levelno < logging.ERROR)
    logger.addHandler(out)

    err = logging.StreamHandler(sys.stderr)
    err.setFormatter(fmt)
    err.setLevel(logging.ERROR)
    logger.addHandler(err)

    os.makedirs("logs", exist_ok=True)
    file_handler = RotatingFileHandler(
        os.path.join("logs", "agent.log"), maxBytes=2_000_000, backupCount=5
    )
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    logger.propagate = False
    _CONFIGURED = True
    return logger
