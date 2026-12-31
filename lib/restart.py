"""Starts the program over, to use new settings."""
import logging
import os
import sys
from time import sleep

from lib.clock_logging import logger


def restart() -> None:
    """
    Replaces this process with a new one running the same command. That's
    quicker than letting systemd do it, and also works without systemd.
    """
    logger.info("Restarting to use the new settings")
    sleep(2)  # the phone may still be loading its last page
    logging.shutdown()
    os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])
