"""Application log: app/logs/app.log.

The console shows the short message; the file keeps the details, including
tracebacks of failed downloads, so a one-off network error is not lost.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

import paths

LOG_PATH = paths.APP_DIR / "logs" / "app.log"


def setup() -> None:
    if logging.getLogger().handlers:
        return
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"),
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
