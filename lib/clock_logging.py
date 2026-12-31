"""The clock's log, in cache/clock.log and optionally the console."""
import logging
import os
from logging.handlers import RotatingFileHandler


class DedupFilter(logging.Filter):
    """Suppress consecutive duplicate log messages; prefix the next distinct one with a count."""
    def __init__(self):
        super().__init__()
        self._last_msg = None
        self._suppressed = 0

    def filter(self, record):
        msg = record.getMessage()
        if msg == self._last_msg:
            self._suppressed += 1
            return False
        if self._suppressed:
            record.msg = f"[+{self._suppressed} suppressed dupes] {record.msg}"
            self._suppressed = 0
        self._last_msg = msg
        return True


def _log_to_file() -> None:
    os.makedirs("cache", exist_ok=True)
    handler = RotatingFileHandler("cache/clock.log", maxBytes=5 * 1024 * 1024, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
    handler.addFilter(DedupFilter())
    logger.addHandler(handler)


def enable_console_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s - %(message)s"))
    logger.addHandler(handler)


logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
_log_to_file()
