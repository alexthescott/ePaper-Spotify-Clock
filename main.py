"""Runs the clock, or draws it once on a computer without a display."""
import argparse
import logging
import sys

from lib.clock import Clock
from lib.clock_logging import enable_console_logging, logger


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument('-v', action='store_true', help='Enable Verbose Logging')
    parser.add_argument('--clock', action='store_true', help='Keep running, even without a display')
    parser.add_argument('--local', action='store_true', help='Draw once to test_output/, even with a display')
    return parser.parse_args()


def log_uncaught(exc_type, exc_value, exc_tb) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return
    logger.critical("Uncaught exception", exc_info=(exc_type, exc_value, exc_tb))


def main() -> None:
    args = parse_args()
    logging.getLogger().setLevel(logging.INFO)
    if args.v:
        enable_console_logging()
    sys.excepthook = log_uncaught

    clock = Clock()
    if args.local:
        clock.display.disconnect()
    if args.local or not (args.clock or clock.display.is_connected()):
        clock.show_once()
    else:
        clock.tick_tock()


if __name__ == "__main__":
    main()
