import os
import threading
from datetime import date, time as datetime_time, timedelta, datetime as dt
from time import monotonic, time, sleep
from typing import List, Optional

from lib.album_art import AlbumArt
from lib.clock_logging import logger
from lib.day_screen import DayScreen
from lib.display import Display
from lib.display_settings import DisplaySettings, display_settings
from lib.draw import Draw
from lib.logins import Logins
from lib.overnight import Forecast, draw_night_time, draw_overnight
from lib.phone_server import PhoneServer
from lib.phone_site import PhoneSite
from lib.restart import restart
from lib.schedule import (
    LOGIN_CODE_HIDDEN_HOUR, MIN_SECONDS_BETWEEN_FULL_REFRESHES, MUSIC_GRACE_SECONDS, NIGHT_REDRAW_SECONDS,
    NIGHT_RETRY_SECONDS, RETRY_SECONDS, TICKS_PER_FULL_REFRESH, WEATHER_REFRESH_SECONDS)
from lib.song_watch import SongWatch
from lib.spotify_user import SpotifyUser
from lib.startup_address import StartupAddress
from lib.weather import NO_TEMPERATURES, SunsetTime, Temperatures, Weather, is_dark_out


class Clock:
    """Keeps the screen up to date with the music, the weather and the time."""
    def __init__(self) -> None:
        logger.info("\n\t-- Clock Init --\n" + "-" * 101)
        self.ds: DisplaySettings = display_settings
        self.display: Display = Display()
        self.image_obj: Draw = Draw()
        self.album_art: AlbumArt = AlbumArt(self.ds.four_gray_scale)
        self.flip_to_dark: bool = self.ds.always_dark_mode
        self.last_full_refresh: float = 0.0
        self.time_elapsed: float = 15.0  # how long the last full refresh took
        self.is_night_mode: bool = False
        self.night_time: Optional[str] = None  # the time on the night screen; V1 displays leave it out
        self.night_shown_for: Optional[date] = None  # the date on the night screen, if it's up

        self.weather: Weather = Weather()
        self.weather_info: Optional[Temperatures] = None
        self.sunset_info: Optional[SunsetTime] = None
        self.weather_updated_at: float = 0.0

        self.users = [SpotifyUser(self.ds.name_1, self.ds.single_user)]
        if not self.ds.single_user:
            self.users.append(SpotifyUser(self.ds.name_2, self.ds.single_user, main_user=False))
        self.wake: threading.Event = threading.Event()  # set when someone logs in, or uses the settings page
        self.logins: Logins = Logins(self.users, on_success=self.wake.set)
        self.songs: SongWatch = SongWatch(self.logins)
        self.phone_site: PhoneSite = PhoneSite(is_first_start=False, on_change=self.wake.set)
        self.address: StartupAddress = StartupAddress(self.phone_site, self.logins)

    def start_settings_page(self) -> None:
        """Lets phones on the same network change the settings, unless that's turned off."""
        if self.ds.settings_page:
            PhoneServer(self.phone_site).start()

    # ---- Waiting ----------------------------------------------------------------------------------
    def pause(self, seconds: float) -> bool:
        """Sleeps, or returns True early if someone logs in or uses the settings page."""
        woken = self.wake.wait(max(seconds, 0))
        self.wake.clear()
        return woken

    def wait(self, seconds: float) -> bool:
        """
        Sleeps, or returns True early if the screen needs a full refresh:
        someone logged in or opened the settings page, a new song started, the
        settings page's address was up for long enough, or it's time for the
        night screen because the music stopped a while ago.
        """
        until = time() + seconds
        while True:
            now = time()
            if self.address.seconds_left() <= 0:
                self.address.was_drawn(False)  # it ends one wait, even if the next drawing fails
                return True
            if self._is_moon_due():
                return True
            if self.songs.has_new_song:
                if now >= self._next_song_refresh():
                    return True
            elif self.songs.next_check is not None and now >= self.songs.next_check:
                self.songs.check()
                continue
            if now >= until:
                return False
            if self.pause(self._next_event(now, until) - now):
                return True

    def _is_moon_due(self) -> bool:
        return not self.is_night_mode and self.is_night()

    def _next_song_refresh(self) -> float:
        return self.last_full_refresh + MIN_SECONDS_BETWEEN_FULL_REFRESHES

    def _next_event(self, now: float, until: float) -> float:
        """When the next thing wait() looks out for can happen, or until if that's sooner."""
        song_event = self._next_song_refresh() if self.songs.has_new_song else self.songs.next_check
        moon_event = self.music_grace_ends()
        until = min(until, now + self.address.seconds_left())
        return min([until] + [event for event in (song_event, moon_event) if event is not None and event > now])

    # ---- Weather ----------------------------------------------------------------------------------
    def refresh_weather(self) -> None:
        """Updates the weather if it's missing or getting old."""
        is_missing = self.weather_info in (None, NO_TEMPERATURES)
        if is_missing or time() - self.weather_updated_at >= WEATHER_REFRESH_SECONDS:
            self.weather_updated_at = time()
            self.set_weather()
            self.set_sunset_info()

    def _fill_in_weather(self) -> None:
        if not self.weather_info:
            self.set_weather()
        if not self.sunset_info:
            self.set_sunset_info()

    def set_weather(self) -> None:
        self.weather_info = self.weather.get_current_temperature_info()

    def set_sunset_info(self) -> None:
        self.sunset_info = self.weather.get_sunset_info()
        if self.ds.sunset_flip:
            self.flip_to_dark = self.ds.always_dark_mode or is_dark_out(self.sunset_info)

    # ---- The time ---------------------------------------------------------------------------------
    def push_time(self, time_str: str) -> None:
        """Changes just the time on the display, between full refreshes."""
        logger.info("\ttime_str:%s", time_str)
        old = self.image_obj.get_image_obj().copy()
        if self.night_shown_for:
            draw_night_time(self.image_obj, time_str)
        else:
            self.image_obj.replace_time(time_str, self.flip_to_dark)
        self.display.change(old, self.image_obj.get_image_obj())

    def get_time_str(self) -> str:
        return self.format_time(dt.now())

    def format_time(self, moment: dt) -> str:
        return moment.strftime("%-H:%M") if self.ds.twenty_four_hour_clock else moment.strftime("%-I:%M%p").lower()

    # ---- Night ------------------------------------------------------------------------------------
    def is_night(self) -> bool:
        """
        Whether to show the moon: at night, once nobody has listened to anything
        for a while. A login code stays up for the first part of it.
        """
        now = dt.now()
        if self.phone_site.access.code() or self.address.find():
            return False
        if self.ds.night_end_hour <= now.hour < self.ds.night_start_hour:
            return False
        if self.logins.logged_out and not LOGIN_CODE_HIDDEN_HOUR <= now.hour < self.ds.night_end_hour:
            return False
        return time() >= self.music_grace_ends()

    def music_grace_ends(self) -> float:
        return max(user.last_heard_at for user in self.users) + MUSIC_GRACE_SECONDS

    def night(self) -> None:
        """
        One round of night mode: draws the moon if it's due, or else just changes
        the time, then sleeps until music starts or the time or date changes.
        """
        self.logins.update()
        if self.night_shown_for is None:
            self.songs.check()  # after a restart, music may already be playing
            if not self.is_night():
                return
        if not self._is_night_screen_due():
            self._tick_night_time()
        elif not self._refresh_night_screen():
            self.wait(NIGHT_RETRY_SECONDS)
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
        """Draws the night screen. On any failure the last image stays up, and this returns False."""
        now = dt.now()
        try:
            self._show_night_screen(now)
        except Exception as e:
            logger.exception("Night screen failed: %s", e)
            return False
        self.night_shown_for = now.date()
        self.last_full_refresh = time()
        for user in self.users:
            user.shows_listening = False  # so even the same song coming back on counts as new
        return True

    def _show_night_screen(self, now: dt) -> None:
        forecast = self._coming_days_forecast(now)
        self.image_obj.clear_image()
        self.night_time = self.get_time_str() if self.ds.partial_update else None
        draw_overnight(self.image_obj, now, forecast, self.weather.lat_long, self.night_time)
        self.display.show(self.image_obj.get_image_obj())

    def _wait_for_night_change(self) -> None:
        now = dt.now()
        if self.ds.partial_update:
            if self.get_time_str() == self.night_time:  # or the minute changed while drawing
                self.wait(61 - now.second)
            return
        if now.hour < self.ds.night_end_hour:
            changes_at = dt.combine(now.date(), datetime_time(self.ds.night_end_hour))
        else:
            changes_at = dt.combine(now.date() + timedelta(days=1), datetime_time.min)  # midnight
        self.wait(min(NIGHT_RETRY_SECONDS, (changes_at - now).total_seconds() + 1))

    def _coming_days_forecast(self, now: dt) -> Optional[Forecast]:
        is_evening = now.hour >= self.ds.night_end_hour
        try:
            return self.weather.get_forecast(now.date() + timedelta(days=1 if is_evening else 0))
        except Exception as e:
            logger.exception("No forecast for the night screen: %s", e)
            return None

    # ---- Day --------------------------------------------------------------------------------------
    def tick_tock(self) -> None:
        """
        Runs the clock forever. A bad round logs and sleeps instead of crashing
        the process. A display that hangs still ends it (see lib/display.py).
        """
        while True:
            if self.phone_site.is_finished():
                restart()
            try:
                self.is_night_mode = self.is_night()
                if self.is_night_mode:
                    self.night()
                else:
                    self.night_shown_for = None
                    self.day()
            except Exception as e:
                logger.exception("tick_tock iteration failed: %s — sleeping %ds and retrying", e, RETRY_SECONDS)
                sleep(RETRY_SECONDS)

    def day(self) -> None:
        """One full refresh, then two minutes of changing just the time."""
        start = monotonic()  # the Pi corrects its time soon after it's plugged in, maybe during this refresh
        self.image_obj.clear_image()
        self.refresh_weather()
        # The refresh takes a few seconds, so show the time it will be by then
        time_str = self.format_time(dt.now() + timedelta(seconds=self.time_elapsed))
        logger.info("Time: %s", time_str)
        self._log_open_files()
        addresses = self.build_image(time_str)
        self.display.show(self.image_obj.get_image_obj())
        self.address.was_drawn(bool(addresses))
        self.last_full_refresh = time()
        self.songs.restart()
        self.time_elapsed = monotonic() - start
        logger.info("\t%.2f\tseconds per loop", self.time_elapsed)
        self._wait_for_next_refresh(time_str)

    def _wait_for_next_refresh(self, time_str: str) -> None:
        """Waits about three minutes, or less if a new song starts, changing the time if the display can."""
        if not self.ds.partial_update:
            self.wait(TICKS_PER_FULL_REFRESH * 60 + 62 - dt.now().second - self.time_elapsed)
            return
        for _ in range(TICKS_PER_FULL_REFRESH):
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

    def build_image(self, time_str: Optional[str] = None) -> List[str]:
        """
        Draws the day's screen on a cleared image. The time defaults to the
        current one. Returns the settings page's addresses, if they're on it.
        """
        self.logins.update()
        self._fill_in_weather()
        code = self.phone_site.access.code()
        addresses = [] if code else self.address.find()
        screen = DayScreen(self.image_obj, self.album_art, self.weather, self.logins, self.flip_to_dark, code, addresses)
        screen.draw(time_str or self.get_time_str(), self.weather_info)
        return addresses

    def show_once(self) -> None:
        self.build_image()
        self.display.show(self.image_obj.get_image_obj())
