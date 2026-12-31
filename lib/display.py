"""The e-paper display, or a stand-in that saves pictures on a computer without one."""
import logging
import os
import threading
from typing import Any, Callable

from PIL import Image

from lib.clock_logging import logger
from lib.display_settings import display_settings
from lib.panel import show_four_grays, wake_update_sleep

# A healthy start or full refresh takes a few seconds, even on a Pi Zero.
START_TIMEOUT = 45
DRAW_TIMEOUT = 120

STAND_IN_FILE = "test_output/clock_output.png"


def run_or_exit(action: Callable[[], None], timeout: float) -> None:
    """
    Runs a display call, killing the process if it hangs so systemd can
    restart it. The driver waits on the BUSY pin with no timeout of its own.

    os._exit is deliberate: sys.exit would run cleanup that can block on
    the same stuck hardware. Errors from the call are re-raised here.
    """
    errors = []

    def target() -> None:
        try:
            action()
        except Exception as e:
            errors.append(e)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        logger.critical("Display did not respond within %s seconds, exiting so systemd can restart us", timeout)
        logging.shutdown()
        os._exit(1)
    if errors:
        raise errors[0]


class Display:
    def __init__(self) -> None:
        self.ds = display_settings
        self.epd = self._find_driver()
        self.is_awake = False

    def _find_driver(self) -> Any:
        """Waveshare's driver for the display, or None where it isn't installed."""
        try:
            from waveshare_epd import epd4in2, epd4in2_V2  # type: ignore
        except ImportError:
            return None
        return epd4in2_V2.EPD() if self.ds.use_epd_lib_V2 else epd4in2.EPD()

    def is_connected(self) -> bool:
        return self.epd is not None

    def disconnect(self) -> None:
        """Saves pictures from now on, even if there's a display."""
        self.epd = None

    def show(self, image: Image.Image) -> None:
        """
        One full refresh. Raises an error if the display doesn't start.

        A partial update wakes the panel itself, and leaves it needing a fresh
        start before the next full refresh, so V2 panels always sleep in between.
        """
        if not self.is_connected():
            self._save(image)
            return
        if not self.is_awake:
            run_or_exit(self.start, START_TIMEOUT)
            self.is_awake = True
        try:
            logger.info("\tDrawing Image to EPD")
            run_or_exit(lambda: self.send(image), DRAW_TIMEOUT)
        finally:
            if self.ds.partial_update or self.ds.sleep_epd:
                logger.info("\tSleeping EPD")
                self.is_awake = False
                run_or_exit(self.epd.sleep, DRAW_TIMEOUT)

    def change(self, old: Image.Image, new: Image.Image) -> None:
        """Turns old, which is on the display, into new without a full refresh. V2 panels only."""
        if self.is_connected():
            run_or_exit(lambda: wake_update_sleep(self.epd, old, new), DRAW_TIMEOUT)
        else:
            self._save(new)

    def start(self) -> None:
        try:
            if self.ds.four_gray_scale:
                self.epd.Init_4Gray()
            else:
                self.epd.init()
        except Exception:
            self._release_pins()
            raise

    def _release_pins(self) -> None:
        try:
            self.epd.epdconfig.module_exit()
        except Exception as e:
            logger.error("Failed to clean up EPD GPIO/SPI after failed init: %s", e)

    def send(self, image: Image.Image) -> None:
        if not self.ds.four_gray_scale:
            self.epd.display(self.epd.getbuffer(image))
        elif self.ds.use_epd_lib_V2:
            show_four_grays(self.epd, image)
        else:
            self.epd.display_4Gray(self.epd.getbuffer_4Gray(image))

    @staticmethod
    def _save(image: Image.Image) -> None:
        logger.info("\tSaving Image Locally")
        os.makedirs(os.path.dirname(STAND_IN_FILE), exist_ok=True)
        image.save(STAND_IN_FILE)
