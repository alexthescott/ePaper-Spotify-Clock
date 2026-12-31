"""Keeps track of who is logged in to Spotify, and helps those who aren't back in."""
from typing import Callable, List, Optional

from lib.clock_logging import logger
from lib.spotify_reauth import LoginServer
from lib.spotify_user import SpotifyUser

EXPIRY_WARNING_DAYS = 14


class Logins:
    def __init__(self, users: List[SpotifyUser], on_success: Callable[[], None]):
        """on_success is called from another thread, as soon as someone has logged in."""
        self.users = users
        self.on_success = on_success
        self.logged_out: List[SpotifyUser] = []
        self.server: Optional[LoginServer] = None

    def update(self) -> None:
        """
        Notices finished logins, and runs a login server for the first user who's
        logged out. self.logged_out then stays fixed for the whole frame.
        """
        for user in self.users:
            user.login.pick_up_new_login()
        self.logged_out = [user for user in self.users if user.login.needs_reauth]
        self._stop_finished_server()
        if self.logged_out and not self.server:
            self._start_server(self.logged_out[0])

    def _stop_finished_server(self) -> None:
        if self.server and not (self.logged_out and self.logged_out[0].main_user == self.server.main_user):
            self.server.stop()
            self.server = None

    def _start_server(self, user: SpotifyUser) -> None:
        try:
            self.server = LoginServer(user.name, user.main_user, on_success=self.on_success)
        except OSError as e:
            logger.error("Could not start the login server: %s", e)

    def logged_in(self) -> List[SpotifyUser]:
        return [user for user in self.users if user not in self.logged_out]

    def url(self) -> Optional[str]:
        """Where the first logged-out user can log in, or None if the clock can't be reached."""
        return self.server.url() if self.server else None

    def expiry_warning_days(self) -> Optional[int]:
        """
        Days until the first login expires, if that's soon. Users who are already
        logged out don't count, since they get a login code instead.
        """
        days_left = [user.login.days_left() for user in self.users if not user.login.needs_reauth]
        return min((days for days in days_left if days is not None and days <= EXPIRY_WARNING_DAYS), default=None)
