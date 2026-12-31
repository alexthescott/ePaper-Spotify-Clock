"""Shows the settings page's address for a while after the clock is plugged in, for anyone who lost it."""
import time
from pathlib import Path
from typing import List

from lib.logins import Logins
from lib.phone_site import PhoneSite
from lib.schedule import ADDRESS_SECONDS, JUST_PLUGGED_IN_SECONDS

UPTIME_FILE = Path("/proc/uptime")


def is_just_plugged_in() -> bool:
    """Whether the Pi started recently, so that a restart of only this program doesn't count."""
    try:
        return float(UPTIME_FILE.read_text().split()[0]) < JUST_PLUGGED_IN_SECONDS
    except OSError:
        return True  # not on Linux, so someone is trying the clock out


class StartupAddress:
    def __init__(self, site: PhoneSite, logins: Logins):
        self.site = site
        self.logins = logins
        self._ends = float("inf") if is_just_plugged_in() else float("-inf")
        self._is_on_screen = False

    def find(self) -> List[str]:
        """
        The page's addresses while they should show, the number first. There are
        none while a login needs the screen, as two codes are easy to mix up, or
        once a phone has found the page.
        """
        if time.monotonic() >= self._ends or not self.site.port or self.logins.logged_out or self.site.is_phone_here():
            return []
        if self._ends == float("inf") and not is_just_plugged_in():
            return []  # the network came up too late
        addresses = self.site.addresses()
        return addresses if len(addresses) > 1 else []  # only the name works without a network

    def was_drawn(self, is_on_screen: bool) -> None:
        """Call this once the display is done. The countdown starts the first time the address is on it."""
        self._is_on_screen = is_on_screen
        if is_on_screen and self._ends == float("inf"):
            self._ends = time.monotonic() + ADDRESS_SECONDS

    def seconds_left(self) -> float:
        """Until the address has to go. Infinite if it isn't on the screen."""
        return self._ends - time.monotonic() if self._is_on_screen else float("inf")
