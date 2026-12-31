"""A clock without keys: shows how to set it up from a phone, until that's done."""
import threading
from datetime import datetime as dt
from time import monotonic
from typing import Optional

from lib.clock_logging import logger
from lib.display import Display
from lib.display_settings import display_settings
from lib.draw import Draw
from lib.phone_server import PhoneServer
from lib.phone_site import PhoneSite
from lib.schedule import NIGHT_REDRAW_SECONDS, RETRY_SECONDS
from lib.setup_screen import draw_first_start, draw_progress


class FirstStart:
    def __init__(self) -> None:
        self.ds = display_settings
        self.display = Display()
        self.image = Draw()
        self.changed = threading.Event()
        self.site = PhoneSite(is_first_start=True, on_change=self.changed.set)
        self.server = PhoneServer(self.site)
        self.shown: Optional[tuple] = None  # what's on the screen, apart from the time
        self.shown_time = ""
        self.drawn_at = 0.0

    def run(self) -> None:
        """Returns once the clock is set up. The server keeps running, as the phone may still be loading its last page."""
        logger.info("This clock isn't set up yet, so waiting for a phone")
        while not self.site.is_finished():
            try:
                self.show()
                seconds = 61 - dt.now().second
            except Exception as e:
                logger.exception("Couldn't show how to set up the clock: %s", e)
                self.shown = None
                seconds = RETRY_SECONDS
            self.changed.wait(seconds)
            self.changed.clear()

    def show(self) -> None:
        """Draws what's next if that changed, or else just changes the time."""
        if not self.server.httpd:
            self.server.start()
        wanted = self._what_to_show()
        time_str = dt.now().strftime("%-H:%M" if self.ds.twenty_four_hour_clock else "%-I:%M%p").lower()
        if wanted != self.shown or monotonic() - self.drawn_at >= NIGHT_REDRAW_SECONDS:
            self._draw(wanted, time_str)
        elif time_str != self.shown_time and self.ds.partial_update:
            old = self.image.get_image_obj().copy()
            self.image.replace_time(time_str, dark_mode=False)
            self.display.change(old, self.image.get_image_obj())
        self.shown_time = time_str

    def _what_to_show(self) -> tuple:
        """The progress while a phone is connected and not asking for another code, or else the QR code."""
        access = self.site.access
        with self.server.lock:  # not halfway through letting a phone in
            if self.site.is_phone_here() and not access.code():
                return "progress", self.site.steps_done()
            if not access.code():
                access.request(seconds=float("inf"))
            return "code", self.server.url(), access.code()

    def _draw(self, wanted: tuple, time_str: str) -> None:
        self.image.clear_image()
        if wanted[0] == "progress":
            draw_progress(self.image, time_str, wanted[1])
        else:
            draw_first_start(self.image, time_str, wanted[1], wanted[2] or "------")
        self.display.show(self.image.get_image_obj())
        self.shown, self.drawn_at = wanted, monotonic()
