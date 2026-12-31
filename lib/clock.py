import logging
import os
import re
import threading
from time import time, sleep
from datetime import date, time as datetime_time, timedelta, datetime as dt
from typing import Any, Callable, List, Optional

from PIL import Image

from lib.album_art import AlbumArt
from lib.clock_logging import logger
from lib.display_settings import DisplaySettings, display_settings
from lib.draw import Draw
from lib.overnight import Forecast, draw_night_time, draw_overnight
from lib.panel import show_four_grays, wake_update_sleep
from lib.spotify_reauth import LoginServer
from lib.spotify_user import Listening, SpotifyUser
from lib.weather import SunsetTime, Temperatures, Weather, is_dark_out

# How many days out from a refresh token's 180-day expiry to start showing
# the on-screen reauth warning (see SpotifyUser.days_until_reauth_required).
REAUTH_WARNING_DAYS = 14

# A healthy init or full refresh takes a few seconds, even on a Pi Zero.
EPD_INIT_TIMEOUT = 45
EPD_DRAW_TIMEOUT = 120

WEATHER_REFRESH_SECONDS = 15 * 60

# From 10pm to 6am the clock shows the moon instead, except while someone is
# listening and for a while after they stop.
NIGHT_STARTS = 22
NIGHT_ENDS = 6
MUSIC_GRACE_SECONDS = 15 * 60
NIGHT_REDRAW_SECONDS = 30 * 60  # clears ghosting from the minute updates, and moves the stars

# A full refresh flashes the whole screen, so skipping through songs only
# causes one a minute.
MIN_SECONDS_BETWEEN_FULL_REFRESHES = 60

MINUTES_IN = {"minute": 1, "hour": 60, "day": 24 * 60}

SPOTIFY_TROUBLE = Listening("—", "Spotify unavailable", "", "", "", None, "")


def minutes_idle(time_since: str) -> Optional[int]:
    """How long ago "3 hours ago" was, 0 for "is listening to", or None if that isn't known."""
    if "is listening to" in time_since:
        return 0
    age = re.match(r"(\d+) (minute|hour|day)", time_since)
    return int(age[1]) * MINUTES_IN[age[2]] if age else None


class Clock:
    """Keeps the screen up to date with the music, the weather and the time."""
    def __init__(self) -> None:
        logger.info("\n\t-- Clock Init --\n" + "-" * 101)
        self.ds: DisplaySettings = display_settings
        self.epd: Any = self._find_display()
        self.local_run: bool = self.epd is None
        self.did_epd_init: bool = False
        self.epd_init_success: bool = False

        self.image_obj: Draw = Draw()
        self.album_art: AlbumArt = AlbumArt(self.ds.four_gray_scale)
        self.flip_to_dark: bool = self.ds.always_dark_mode
        self.last_full_refresh: float = 0.0
        self.time_elapsed: float = 15.0  # how long the last full refresh took
        self.night_time: Optional[str] = None  # the time on the night screen; V1 displays leave it out
        self.night_shown_for: Optional[date] = None  # the date on the night screen, if it's up

        self.weather: Weather = Weather()
        self.weather_info: Optional[Temperatures] = None
        self.sunset_info: Optional[SunsetTime] = None
        self.weather_updated_at: float = 0.0

        self.spotify_user_1: SpotifyUser = SpotifyUser(self.ds.name_1, self.ds.single_user)
        self.spotify_user_2: Optional[SpotifyUser] = None
        if not self.ds.single_user:
            self.spotify_user_2 = SpotifyUser(self.ds.name_2, self.ds.single_user, main_user=False)
        self.next_song_check: Optional[float] = None
        self.song_changed: bool = False

        # Logging back in from a phone, see lib/spotify_reauth.py
        self.logged_out: List[SpotifyUser] = []
        self.login_server: Optional[LoginServer] = None
        self.wake: threading.Event = threading.Event()

    def _find_display(self) -> Any:
        """Waveshare's driver for the display, or None where it isn't installed."""
        try:
            from waveshare_epd import epd4in2, epd4in2_V2  # type: ignore
        except ImportError:
            return None
        return epd4in2_V2.EPD() if self.ds.use_epd_lib_V2 else epd4in2.EPD()

    def users(self) -> List[SpotifyUser]:
        return [user for user in (self.spotify_user_1, self.spotify_user_2) if user]

    # ---- Logging in ------------------------------------------------------------------------------
    def get_reauth_warning_days(self) -> Optional[int]:
        """
        Days left before a configured user's Spotify refresh token expires,
        if within the warning window — else None. Drives the bottom-bar reauth
        banner in Draw.draw_date_time_temp. Users who are already logged out
        don't count, since they get a login code instead.
        """
        days_left = [user.days_until_reauth_required() for user in self.users() if not user.needs_reauth]
        return min((days for days in days_left if days is not None and days <= REAUTH_WARNING_DAYS), default=None)

    def update_login_server(self) -> None:
        """
        Notices finished logins, and runs a login server for the first user who's
        logged out. self.logged_out then stays fixed for the whole frame.
        """
        for user in self.users():
            user.pick_up_reauth()
        self.logged_out = [user for user in self.users() if user.needs_reauth]
        first = self.logged_out[0] if self.logged_out else None
        if self.login_server and (first is None or self.login_server.main_user != first.main_user):
            self.login_server.stop()
            self.login_server = None
        if first and not self.login_server:
            try:
                self.login_server = LoginServer(first.name, first.main_user, on_success=self.wake.set)
            except OSError as e:
                logger.error("Could not start the login server: %s", e)

    def draw_login(self, user: SpotifyUser, on_right: bool) -> None:
        """
        Fills a logged-out user's half of the screen.
        """
        first = self.logged_out[0]
        status = "login expired" if user.token_obtained_at else "not logged in"
        if user is first:
            url = self.login_server.url() if self.login_server else None
            self.image_obj.draw_login_code(user.name, url, on_right, self.flip_to_dark, status)
        else:
            self.image_obj.draw_login_queued(user.name, first.name, on_right, status)

    # ---- Waiting ----------------------------------------------------------------------------------
    def pause(self, seconds: float) -> bool:
        """
        Sleeps, or returns True early if someone finishes logging in.
        """
        woken = self.wake.wait(max(seconds, 0))
        self.wake.clear()
        return woken

    def logged_in_users(self) -> List[SpotifyUser]:
        return [user for user in self.users() if user not in self.logged_out]

    def plan_song_check(self) -> None:
        """
        Called after a full refresh, which has just fetched what's playing.
        """
        self.last_full_refresh = time()
        self.song_changed = False
        waits = [wait for wait in (user.next_song_check() for user in self.logged_in_users()) if wait is not None]
        self.next_song_check = time() + min(waits) if waits else None

    def check_songs(self) -> None:
        """
        Looks for a new song. Schedules the next look, unless nothing is playing.
        """
        waits = []
        for user in self.logged_in_users():
            changed, wait = user.check_song()
            if changed:
                logger.info("%s started a new song", user.name)
                self.song_changed = True
            if wait is not None:
                waits.append(wait)
        self.next_song_check = time() + min(waits) if waits else None

    def wait(self, seconds: float, in_night_mode: bool = False) -> bool:
        """
        Sleeps, or returns True early if the screen needs a full refresh:
        someone finished logging in, a new song started, or it's time for the
        night screen because the music stopped a while ago.
        """
        until = time() + seconds
        while True:
            now = time()
            if not in_night_mode and self.is_night():
                return True
            if self.song_changed:
                wake_at = self.last_full_refresh + MIN_SECONDS_BETWEEN_FULL_REFRESHES
                if now >= wake_at:
                    return True
            else:
                wake_at = self.next_song_check
                if wake_at is not None and now >= wake_at:
                    self.check_songs()
                    continue
            if now >= until:
                return False
            grace_ends = self.music_grace_ends()
            if now < grace_ends:
                wake_at = grace_ends if wake_at is None else min(wake_at, grace_ends)
            if self.pause((until if wake_at is None else min(until, wake_at)) - now):
                return True

    # ---- Weather ----------------------------------------------------------------------------------
    def refresh_weather(self) -> None:
        """Updates the weather if it's missing or getting old."""
        is_missing = self.weather_info is None or self.weather_info[0] == "NA"
        if is_missing or time() - self.weather_updated_at >= WEATHER_REFRESH_SECONDS:
            self.weather_updated_at = time()
            self.set_weather()
            self.set_sunset_info()

    def set_weather(self) -> None:
        self.weather_info = self.weather.get_current_temperature_info()

    def set_sunset_info(self) -> None:
        self.sunset_info = self.weather.get_sunset_info()
        if self.ds.sunset_flip:
            self.flip_to_dark = self.ds.always_dark_mode or is_dark_out(self.sunset_info)

    # ---- The display ------------------------------------------------------------------------------
    def save_local_file(self) -> None:
        """Stands in for the display on a computer that has none."""
        self.image_obj.save_png("clock_output")

    def init_epd(self) -> None:
        """Wakes the display up for a full refresh."""
        self.epd_init_success = False
        try:
            if self.ds.four_gray_scale:
                self.epd.Init_4Gray()
            else:
                self.epd.init()
            self.epd_init_success = True
        except Exception as e:
            logger.error("Failed to init EPD: %s", e)
            self.epd_init_success = False
            try:
                self.epd.epdconfig.module_exit()
            except Exception as cleanup_err:
                logger.error("Failed to clean up EPD GPIO/SPI after failed init: %s", cleanup_err)

    def run_epd(self, action: Callable[[], None], timeout: float) -> None:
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

    def draw_to_epd(self) -> None:
        """
        Pushes the current image to the display.
        """
        image = self.image_obj.get_image_obj()
        if not self.ds.four_gray_scale:
            self.epd.display(self.epd.getbuffer(image))
        elif self.ds.use_epd_lib_V2:
            show_four_grays(self.epd, image)
        else:
            self.epd.display_4Gray(self.epd.getbuffer_4Gray(image))

    def show_image(self) -> bool:
        """
        One full refresh with the current image. False if the display didn't start.

        A partial update wakes the panel itself, and leaves it needing a fresh
        init before the next full refresh, so V2 panels always sleep in between.
        """
        if self.local_run:
            logger.info("\tSaving Image Locally")
            self.save_local_file()
            return True
        if not self.did_epd_init:
            self.run_epd(self.init_epd, EPD_INIT_TIMEOUT)
            if not self.epd_init_success:
                return False
            self.did_epd_init = True
        try:
            logger.info("\tDrawing Image to EPD")
            self.run_epd(self.draw_to_epd, EPD_DRAW_TIMEOUT)
        finally:
            if self.ds.partial_update or self.ds.sleep_epd:
                logger.info("\tSleeping EPD")
                self.did_epd_init = False
                self.run_epd(self.epd.sleep, EPD_DRAW_TIMEOUT)
        return True

    def push_time(self, time_str: str) -> None:
        """
        Changes just the time on the display, between full refreshes.
        """
        logger.info("\ttime_str:%s", time_str)
        old = self.image_obj.get_image_obj().copy()
        if self.night_shown_for:
            draw_night_time(self.image_obj, time_str)
        else:
            self.image_obj.replace_time(time_str, self.flip_to_dark)
        if self.local_run:
            self.save_local_file()
        else:
            new = self.image_obj.get_image_obj()
            self.run_epd(lambda: wake_update_sleep(self.epd, old, new), EPD_DRAW_TIMEOUT)

    # ---- Night ------------------------------------------------------------------------------------
    def is_night(self) -> bool:
        """
        Whether to show the moon: at night, once nobody has listened to anything
        for a while. A login code stays up until 2am, for clocks set up at night.
        """
        now = dt.now()
        if NIGHT_ENDS <= now.hour < NIGHT_STARTS:
            return False
        if self.logged_out and not 2 <= now.hour < NIGHT_ENDS:
            return False
        return time() >= self.music_grace_ends()

    def music_grace_ends(self) -> float:
        return max(user.last_heard_at for user in self.users()) + MUSIC_GRACE_SECONDS

    def night(self) -> None:
        """
        One round of night mode: draws the moon if it's due, or else just changes
        the time, then sleeps until music starts or the time or date changes.
        """
        self.update_login_server()
        if self.night_shown_for is None:
            self.check_songs()  # after a restart, music may already be playing
            if not self.is_night():
                return
        if not self._is_night_screen_due():
            self._tick_night_time()
        elif not self._refresh_night_screen():
            self.wait(300, in_night_mode=True)
            return
        self._wait_for_night_change()

    def _is_night_screen_due(self) -> bool:
        is_old = self.ds.partial_update and time() - self.last_full_refresh >= NIGHT_REDRAW_SECONDS
        return self.night_shown_for != dt.now().date() or is_old

    def _tick_night_time(self) -> None:
        time_str = self.get_time_str()
        if not self.ds.partial_update or time_str == self.night_time:
            return
        try:
            self.push_time(time_str)
        except Exception:
            self.last_full_refresh = 0.0  # what's on the display is unknown, so redraw it all
            raise
        self.night_time = time_str

    def _refresh_night_screen(self) -> bool:
        now = dt.now()
        if not self.show_night_screen(now):
            return False
        self.night_shown_for = now.date()
        self.last_full_refresh = time()
        for user in self.users():
            user.shows_listening = False  # so even the same song coming back on counts as new
        return True

    def _wait_for_night_change(self) -> None:
        now = dt.now()
        if self.ds.partial_update:
            if self.get_time_str() == self.night_time:  # or the minute changed while drawing
                self.wait(61 - now.second, in_night_mode=True)
            return
        if now.hour < NIGHT_ENDS:
            changes_at = dt.combine(now.date(), datetime_time(NIGHT_ENDS))
        else:
            changes_at = dt.combine(now.date() + timedelta(days=1), datetime_time.min)  # midnight
        self.wait(min(300, (changes_at - now).total_seconds() + 1), in_night_mode=True)

    def show_night_screen(self, now: dt) -> bool:
        """
        Draws the night sky and the coming day's forecast. On any failure the
        last image stays up until the next try.
        """
        try:
            forecast = self._coming_days_forecast(now)
            self.image_obj.clear_image()
            self.night_time = self.get_time_str() if self.ds.partial_update else None
            draw_overnight(self.image_obj, now, forecast, self.weather.lat_long, self.night_time)
            return self.show_image()
        except Exception as e:
            logger.exception("Night screen failed: %s", e)
            return False

    def _coming_days_forecast(self, now: dt) -> Optional[Forecast]:
        is_evening = now.hour >= NIGHT_ENDS
        try:
            return self.weather.get_forecast(now.date() + timedelta(days=1 if is_evening else 0))
        except Exception as e:
            logger.exception("No forecast for the night screen: %s", e)
            return None

    # ---- Day --------------------------------------------------------------------------------------
    def tick_tock(self) -> None:
        """
        Runs the clock forever. A bad round logs and sleeps instead of crashing
        the process. A display that hangs still ends it (see run_epd).
        """
        while True:
            try:
                if self.is_night():
                    self.night()
                else:
                    self.night_shown_for = None
                    self.day()
            except Exception as e:
                logger.exception("tick_tock iteration failed: %s — sleeping 30s and retrying", e)
                sleep(30)

    def day(self) -> None:
        """One full refresh, then two minutes of changing just the time."""
        start = time()
        self.image_obj.clear_image()
        self.refresh_weather()
        # The refresh takes a few seconds, so show the time it will be by then
        time_str = self.format_time(dt.now() + timedelta(seconds=self.time_elapsed))
        logger.info("Time: %s", time_str)
        self._log_open_files()
        self.build_image(time_str)
        if not self.show_image():
            logger.error("EPD init failed, retrying next loop")
            sleep(30)
            return
        self.plan_song_check()
        self.time_elapsed = time() - start
        logger.info("\t%.2f\tseconds per loop", self.time_elapsed)
        self._wait_for_next_refresh(time_str)

    def _wait_for_next_refresh(self, time_str: str) -> None:
        """Waits about three minutes, or less if a new song starts, changing the time if the display can."""
        if not self.ds.partial_update:
            self.wait(182 - dt.now().second - self.time_elapsed)
            return
        for _ in range(2):
            if self.wait(62 - dt.now().second):
                return
            new_time_str = self.get_time_str()
            if new_time_str != time_str:
                time_str = new_time_str
                self.push_time(time_str)
        self.wait(62 - dt.now().second - self.time_elapsed)

    @staticmethod
    def _log_open_files() -> None:
        """A leak would show up here long before it stops the clock."""
        try:
            logger.info("Open FDs: %d", len(os.listdir(f"/proc/{os.getpid()}/fd")))
        except OSError:
            pass  # not on Linux

    def get_time_str(self) -> str:
        return self.format_time(dt.now())

    def format_time(self, moment: dt) -> str:
        return moment.strftime("%-H:%M") if self.ds.twenty_four_hour_clock else moment.strftime("%-I:%M%p").lower()

    # ---- Drawing the day's screen -----------------------------------------------------------------
    def build_image(self, time_str: Optional[str] = None) -> None:
        """Draws everything on a cleared image. The time defaults to the current one."""
        self.update_login_server()
        self.set_weather_and_sunset_info()
        self.image_obj.draw_date_time_temp(self.weather_info, time_str or self.get_time_str(), self.get_reauth_warning_days())
        self.image_obj.draw_border_lines()
        if self.ds.single_user:
            self.draw_only_user()
        else:
            self.draw_user(self.spotify_user_1, x=5)
            self.draw_user(self.spotify_user_2, x=207)
        if self.flip_to_dark:
            self.image_obj.dark_mode_flip()

    def set_weather_and_sunset_info(self) -> None:
        if not self.weather_info:
            self.set_weather()
        if not self.sunset_info:
            self.set_sunset_info()

    def draw_user(self, user: SpotifyUser, x: int) -> Optional[Listening]:
        """
        Fills half the screen with what someone is listening to, or with a way
        to log in. Trouble with Spotify is shown, and can't stop the clock.
        """
        if user in self.logged_out:
            self.draw_login(user, on_right=x > 200)
            return None
        try:
            listening = Listening(*user.get_spotipy_info())
        except Exception as e:
            logger.exception("Spotify failed for %s: %s", user.name, e)
            listening = SPOTIFY_TROUBLE
        self.draw_track_info(listening, x, user.name)
        return listening

    def draw_track_info(self, listening: Listening, x: int, name: str) -> None:
        is_named_elsewhere = listening.context_type in ("album", "show")
        line_count, line_height = self.image_obj.draw_track_text(listening.track_name, x, 26)
        self.image_obj.draw_artist_text(listening.artist_name, line_count, line_height, x, 210 if is_named_elsewhere else 190)
        if not is_named_elsewhere:
            self.image_obj.draw_spot_context(listening.context_type, listening.context_name, x + 20, 204)
        name_width, name_height = self.image_obj.draw_name(name, x + 3, 0)
        self.image_obj.draw_user_time_ago(listening.time_passed, x + 13 + name_width, name_height // 2)

    def draw_only_user(self) -> None:
        """One user's music on one side, and its cover or the forecast on the other."""
        listening = self.draw_user(self.spotify_user_1, x=5 if self.ds.album_art_right_side else 207)
        if listening is None:
            self.draw_logged_out_album()
            return
        cover = self.album_art.show(listening.image_link)
        if self.should_draw_forecast(listening.time_passed):
            self.image_obj.detailed_weather_album_name(listening.album_name, self.spotify_user_1.is_podcast)
            self.draw_forecast()
            self.draw_cover(cover.thumbnail)
        else:
            context_x = 227 if self.ds.album_art_right_side else 25
            self.image_obj.draw_spot_context("show" if self.spotify_user_1.is_podcast else "album", listening.album_name, context_x, 204)
            self.draw_cover(cover.full)

    def draw_logged_out_album(self) -> None:
        """The forecast if it's enabled, otherwise the "no album art" image."""
        if self.ds.detailed_weather_forecast:
            self.image_obj.draw_forecast_title()
            self.draw_forecast()
        else:
            self.draw_cover(self.album_art.not_available().full)

    def should_draw_forecast(self, time_since: str) -> bool:
        """Whether the music stopped long enough ago to show the coming hours' weather instead of its cover."""
        idle, wanted = minutes_idle(time_since), self.ds.minutes_idle_until_detailed_weather
        return self.ds.detailed_weather_forecast and idle is not None and (idle >= wanted if idle else wanted == 0)

    def draw_forecast(self) -> None:
        self.image_obj.draw_detailed_weather_border()
        self.image_obj.draw_detailed_weather_information(self.weather.get_four_hour_forecast())

    def draw_cover(self, image: Image.Image) -> None:
        self.image_obj.draw_album_image(image, (201 if self.ds.album_art_right_side else 0, 0), self.flip_to_dark)
