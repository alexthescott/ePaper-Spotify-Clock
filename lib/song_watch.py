"""Notices new songs between screen refreshes."""
import time
from typing import List, Optional

from lib.clock_logging import logger
from lib.logins import Logins


class SongWatch:
    def __init__(self, logins: Logins):
        self.logins = logins
        self.has_new_song = False
        self.next_check: Optional[float] = None  # None while everyone is logged out

    def restart(self) -> None:
        """Call after a full refresh, which has just fetched what's playing."""
        self.has_new_song = False
        self._schedule([user.next_song_check() for user in self.logins.logged_in()])

    def check(self) -> None:
        waits = []
        for user in self.logins.logged_in():
            changed, wait = user.check_song()
            waits.append(wait)
            if changed:
                logger.info("%s started a new song", user.name)
                self.has_new_song = True
        self._schedule(waits)

    def _schedule(self, waits: List[Optional[float]]) -> None:
        soonest = min((wait for wait in waits if wait is not None), default=None)
        self.next_check = None if soonest is None else time.time() + soonest
