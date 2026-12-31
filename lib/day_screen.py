"""Draws the clock's normal screen: music, cover or forecast, and the bottom bar."""
import re
from typing import Optional, Sequence

from PIL import Image

from lib.album_art import AlbumArt
from lib.clock_logging import logger
from lib.display_settings import display_settings
from lib.draw import Draw
from lib.logins import Logins
from lib.setup_screen import draw_settings_address, draw_settings_code
from lib.spotify_user import Listening, SpotifyUser
from lib.weather import Temperatures, Weather

LEFT_X, RIGHT_X = 5, 207  # where text starts in each half of the screen

MINUTES_IN = {"minute": 1, "hour": 60, "day": 24 * 60}

SPOTIFY_TROUBLE = Listening("—", "Spotify unavailable", "", "", "", None, "")


def minutes_idle(time_since: str) -> Optional[int]:
    """How long ago "3 hours ago" was, 0 for "is listening to", or None if that isn't known."""
    if "is listening to" in time_since:
        return 0
    age = re.match(r"(\d+) (minute|hour|day)", time_since)
    return int(age[1]) * MINUTES_IN[age[2]] if age else None


class DayScreen:
    """One drawing of the day's screen, on an image that has just been cleared."""
    def __init__(self, image: Draw, album_art: AlbumArt, weather: Weather, logins: Logins, is_dark: bool,
                 settings_code: Optional[str] = None, addresses: Sequence[str] = ()):
        self.ds = display_settings
        self.image = image
        self.album_art = album_art
        self.weather = weather
        self.logins = logins
        self.is_dark = is_dark
        self.settings_code = settings_code  # to show while someone opens the settings page
        self.addresses = addresses  # of the settings page, to show after the clock is plugged in

    def draw(self, time_str: str, temperatures: Optional[Temperatures]) -> None:
        self.image.draw_date_time_temp(temperatures, time_str, self.logins.expiry_warning_days())
        self.image.draw_border_lines()
        if self.ds.single_user:
            self._draw_only_user(self.logins.users[0])
        else:
            for user, x in zip(self.logins.users, (LEFT_X, RIGHT_X)):
                self._draw_user(user, x)
        on_right = self.ds.album_art_right_side or not self.ds.single_user
        if self.settings_code:
            draw_settings_code(self.image, self.settings_code, on_right)
        elif self.addresses:
            draw_settings_address(self.image, self.addresses, on_right, self.is_dark)
        if self.is_dark:
            self.image.dark_mode_flip()

    def _draw_only_user(self, user: SpotifyUser) -> None:
        """One user's music on one side, and its cover or the forecast on the other."""
        x = LEFT_X if self.ds.album_art_right_side else RIGHT_X
        if user in self.logins.logged_out:
            self._draw_login(user, x)
            self._draw_beside_login()
            return
        listening = self._find_listening(user)
        self._draw_listening(listening, x, user.name)
        cover = self.album_art.show(listening.image_link)
        if self._should_draw_forecast(listening.time_passed):
            self.image.detailed_weather_album_name(listening.album_name, user.is_podcast)
            self._draw_forecast()
            self._draw_cover(cover.thumbnail)
        else:
            context_x = 227 if self.ds.album_art_right_side else 25
            self.image.draw_spot_context("show" if user.is_podcast else "album", listening.album_name, context_x, 204)
            self._draw_cover(cover.full)

    def _draw_user(self, user: SpotifyUser, x: int) -> None:
        if user in self.logins.logged_out:
            self._draw_login(user, x)
        else:
            self._draw_listening(self._find_listening(user), x, user.name)

    @staticmethod
    def _find_listening(user: SpotifyUser) -> Listening:
        """Trouble with Spotify is shown, and can't stop the clock."""
        try:
            return Listening(*user.get_spotipy_info())
        except Exception as e:
            logger.exception("Spotify failed for %s: %s", user.name, e)
            return SPOTIFY_TROUBLE

    def _draw_listening(self, listening: Listening, x: int, name: str) -> None:
        is_named_elsewhere = listening.context_type in ("album", "show")
        self.image.draw_song(listening.track_name, listening.artist_name, x, 26, 210 if is_named_elsewhere else 190)
        if not is_named_elsewhere:
            self.image.draw_spot_context(listening.context_type, listening.context_name, x + 20, 204)
        name_width, name_height = self.image.draw_name(name, x + 3, 0)
        self.image.draw_user_time_ago(listening.time_passed, x + 13 + name_width, name_height // 2)

    def _draw_login(self, user: SpotifyUser, x: int) -> None:
        first = self.logins.logged_out[0]
        on_right = x == RIGHT_X
        status = "login expired" if user.login.obtained_at else "not logged in"
        if user is first:
            self.image.draw_login_code(user.name, self.logins.url(), on_right, self.is_dark, status)
        else:
            self.image.draw_login_queued(user.name, first.name, on_right, status)

    def _draw_beside_login(self) -> None:
        """The forecast if it's enabled, otherwise the "no album art" image."""
        if self.ds.detailed_weather_forecast:
            self.image.draw_forecast_title()
            self._draw_forecast()
        else:
            self._draw_cover(self.album_art.not_available().full)

    def _should_draw_forecast(self, time_since: str) -> bool:
        """Whether the music stopped long enough ago to show the coming hours' weather instead of its cover."""
        idle, wanted = minutes_idle(time_since), self.ds.minutes_idle_until_detailed_weather
        return self.ds.detailed_weather_forecast and idle is not None and (idle >= wanted if idle else wanted == 0)

    def _draw_forecast(self) -> None:
        self.image.draw_detailed_weather_border()
        self.image.draw_detailed_weather_information(self.weather.get_four_hour_forecast())

    def _draw_cover(self, image: Image.Image) -> None:
        self.image.draw_album_image(image, (201 if self.ds.album_art_right_side else 0, 0), self.is_dark)
