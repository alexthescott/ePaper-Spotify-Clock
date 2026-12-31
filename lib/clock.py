import logging
import os
import re
import shutil
import threading
from time import time, sleep
from datetime import date, time as datetime_time, timedelta, datetime as dt
from typing import Callable, List, NoReturn, Optional, Tuple

from lib.display_settings import DisplaySettings, display_settings
from lib.draw import Draw
from lib.weather import Weather, WeatherInfo, SunsetInfo, FourHourForecast
from lib.overnight import draw_night_time, draw_overnight
from lib.partial_update import wake_update_sleep
from lib.spotify_reauth import LoginServer
from lib.spotify_user import SpotifyUser
from lib.misc import Misc
from lib.clock_logging import logger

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

class Clock:
    """
    Clock updates the screen with the current Spotify info, time, date, and weather on a regular loop.
    Clock caches the local context of the Spotify user, and will only update the context if the user has changed.
    """
    def __init__(self) -> None:
        logger.info("\n\t-- Clock Init --\n-----------------------------------------------------------------------------------------------------")
        self.local_run: bool = False
        try:
            from waveshare_epd import epd4in2_V2, epd4in2 # type: ignore
        except ImportError:
            self.local_run = True

        # EPD vars/settings
        self.ds: DisplaySettings = display_settings
        self.epd: Optional[None] = None
        if not self.local_run:
            self.epd = epd4in2_V2.EPD() if self.ds.use_epd_lib_V2 else epd4in2.EPD()
        self.did_epd_init: bool = False
        self.weather_updated_at: float = 0.0
        self.last_full_refresh: float = 0.0
        self.next_song_check: Optional[float] = None
        self.song_changed: bool = False
        self.night_time: Optional[str] = None  # the time on the night screen; V1 displays leave it out
        self.night_shown_for: Optional[date] = None  # the date on the night screen, if it's up
        self.time_elapsed: float = 15.0
        self.old_time: Optional[dt] = None
        self.flip_to_dark: bool = self.ds.always_dark_mode

        # Weather/Sunset vars
        self.weather_info: Optional[WeatherInfo] = None
        self.sunset_info: Optional[SunsetInfo] = None
        self.four_hour_forecast: Optional[FourHourForecast] = None
        self.get_new_album_art: Optional[bool] = False if self.ds.single_user else None
        self.draw_detailed_weather: bool = False

        # Initialize Info/Drawing Libs/Users
        self.image_obj: Draw = Draw(self.local_run)
        self.weather: Weather = Weather()
        self.misc: Misc = Misc()
        self.spotify_user_1: SpotifyUser = SpotifyUser(self.ds.name_1, self.ds.single_user)
        self.track_1 = ""
        self.artist_1 = ""
        self.time_since_1 = ""
        self.track_image_link = ""
        self.ctx_type_1: str = ""
        self.ctx_title_1: str = ""
        self.old_album_name1: str = ""
        self.old_image_link: Optional[str] = ""
        self.album_name_1: str = ""
        self.spotify_user_2: Optional[SpotifyUser] = SpotifyUser(self.ds.name_2, self.ds.single_user, main_user=False) if not self.ds.single_user else None
        self.ctx_type_2: str = ""
        self.ctx_title_2: str = ""

        # Logging back in from a phone, see lib/spotify_reauth.py
        self.logged_out: List[SpotifyUser] = []
        self.login_server: Optional[LoginServer] = None
        self.wake: threading.Event = threading.Event()

    def get_reauth_warning_days(self) -> Optional[int]:
        """
        Days left before a configured user's Spotify refresh token expires,
        if within the warning window — else None. Drives the bottom-bar reauth
        banner in Draw.draw_date_time_temp. Users who are already logged out
        don't count, since they get a login code instead.
        """
        users = [u for u in (self.spotify_user_1, self.spotify_user_2) if u and not u.needs_reauth]
        known_days = [days for u in users if (days := u.days_until_reauth_required()) is not None]
        if not known_days:
            return None
        days_left = min(known_days)
        return days_left if days_left <= REAUTH_WARNING_DAYS else None

    def update_login_server(self) -> None:
        """
        Runs a login server for the first logged-out user, and stops it once
        they're back. self.logged_out then stays fixed for the whole frame.
        """
        self.logged_out = [u for u in (self.spotify_user_1, self.spotify_user_2) if u and u.needs_reauth]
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
        Draws a logged-out user's half of the screen.
        """
        first = self.logged_out[0]
        status = "login expired" if user.token_obtained_at else "not logged in"
        if user is first:
            url = self.login_server.url() if self.login_server else None
            self.image_obj.draw_login_code(user.name, url, on_right, self.flip_to_dark, status)
        else:
            self.image_obj.draw_login_queued(user.name, first.name, on_right, status)

    def pause(self, seconds: float) -> bool:
        """
        Sleeps, or returns True early if someone finishes logging in.
        """
        woken = self.wake.wait(max(seconds, 0))
        self.wake.clear()
        return woken

    def logged_in_users(self) -> List[SpotifyUser]:
        return [user for user in (self.spotify_user_1, self.spotify_user_2) if user and user not in self.logged_out]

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

    def set_weather(self) -> None:
        """
        Sets the weather information for the clock.
        """
        self.weather_info: WeatherInfo = self.weather.get_current_temperature_info()

    def set_sunset_info(self) -> None:
        """
        Sets the sunset information for the clock.
        """
        self.sunset_info: SunsetInfo = self.weather.get_sunset_info()
        flip_to_dark_before: bool = self.flip_to_dark
        if self.ds.sunset_flip:
            self.flip_to_dark = self.misc.has_sun_set(self.sunset_info, self.ds.sunset_flip) or self.ds.always_dark_mode
            if not flip_to_dark_before and self.flip_to_dark:
                self.get_new_album_art = True

    def set_four_hour_forecast(self) -> None:
        """
        Sets the 4-hour forecast for the clock.
        """
        self.four_hour_forecast: FourHourForecast = self.weather.get_four_hour_forecast()

    def save_local_file(self) -> None:
        """
        Saves the image object "clock_output.png" for later reference
        """
        self.image_obj.save_png("clock_output")
        
    def init_epd(self) -> NoReturn:
        """
        Used to initialize the EPD display within a thread to prevent blocking the main loop.
        """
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
        if self.ds.four_gray_scale:
            self.epd.display_4Gray(self.epd.getbuffer_4Gray(image))
        else:
            self.epd.display(self.epd.getbuffer(image))

    def push_time(self, time_str: str) -> None:
        """
        Changes just the time on the display, between full refreshes.
        """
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
        users = [user for user in (self.spotify_user_1, self.spotify_user_2) if user]
        return max(user.last_heard_at for user in users) + MUSIC_GRACE_SECONDS

    def night(self) -> None:
        """
        One round of night mode: draws the moon if it's due, or else just changes
        the time, then sleeps until music starts or the time or date changes.
        """
        for user in filter(None, (self.spotify_user_1, self.spotify_user_2)):
            user.pick_up_reauth()
        self.update_login_server()
        if self.night_shown_for is None:
            self.check_songs()  # after a restart, music may already be playing
            if not self.is_night():
                return
        now = dt.now()
        ticks = self.ds.partial_update
        is_due = self.night_shown_for != now.date() or ticks and time() - self.last_full_refresh >= NIGHT_REDRAW_SECONDS
        if not is_due:
            time_str = self.get_time_str()
            if ticks and time_str != self.night_time:
                logger.info("\ttime_str:%s", time_str)
                try:
                    self.push_time(time_str)
                except Exception:
                    self.last_full_refresh = 0.0  # what's on the display is unknown, so redraw it all
                    raise
                self.night_time = time_str
        elif not self.show_night_screen(now):
            self.wait(300, in_night_mode=True)
            return
        else:
            self.night_shown_for = now.date()
            self.last_full_refresh = time()
            for user in filter(None, (self.spotify_user_1, self.spotify_user_2)):
                user.shows_listening = False  # so even the same song coming back on counts as new
        now = dt.now()
        if ticks:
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
        Draws the night sky and the coming day's forecast, then puts the display
        to sleep. On any failure the last image stays up until the next try.
        """
        try:
            try:
                forecast = self.weather.get_forecast(now.date() + timedelta(days=1 if now.hour >= NIGHT_ENDS else 0))
            except Exception as e:
                logger.exception("No forecast for the night screen: %s", e)
                forecast = None
            self.image_obj.clear_image()
            self.night_time = self.get_time_str() if self.ds.partial_update else None
            draw_overnight(self.image_obj, now, forecast, self.weather.lat_long, self.night_time)
            if self.local_run:
                self.save_local_file()
                return True
            self.epd_init_success = False
            self.run_epd(self.init_epd, EPD_INIT_TIMEOUT)
            if not self.epd_init_success:
                return False
            try:
                self.run_epd(self.draw_to_epd, EPD_DRAW_TIMEOUT)
            finally:
                logger.info("\tSleeping EPD")
                self.did_epd_init = False
                self.run_epd(self.epd.sleep, EPD_DRAW_TIMEOUT)
            logger.info("Night screen drawn")
            return True
        except Exception as e:
            logger.exception("Night screen failed: %s", e)
            return False

    def tick_tock(self):
        """
        Main loop for the clock functionality.
        continuously updates the clock display and handles various operations based on the current time.

        The loop body is wrapped in try/except so a single bad iteration logs and sleeps
        instead of crashing the process and forcing launch_epaper.sh to restart it.
        A display that hangs still ends the process (see run_epd).
        """
        while True:
            try:
                if self.is_night():
                    self.night()
                    continue
                self.night_shown_for = None

                # Used to 'push' our clock timing forward to account for EPD time
                start = time()

                if not self.did_epd_init:
                    if not self.local_run:
                        self.epd_init_success = False
                        self.run_epd(self.init_epd, EPD_INIT_TIMEOUT)
                        if not self.epd_init_success:
                            logger.error("EPD init failed, retrying next loop")
                            sleep(30)
                            continue
                        else:
                            logger.info("EPD Initialized")
                    self.did_epd_init = True

                self.image_obj.clear_image()
                if self.weather_info is None or self.weather_info[0] == "NA" or time() - self.weather_updated_at >= WEATHER_REFRESH_SECONDS:
                    self.weather_updated_at = time()
                    self.set_weather()
                    self.set_sunset_info()
                    if self.ds.detailed_weather_forecast and self.draw_detailed_weather:
                        self.set_four_hour_forecast()
                sec_left, time_str = self.get_time_from_date_time()
                logger.info("Time: %s", time_str)
                try:
                    open_fd_count = len(os.listdir(f"/proc/{os.getpid()}/fd"))
                    logger.info("Open FDs: %d", open_fd_count)
                except OSError:
                    pass

                self.build_image(time_str)

                if self.did_epd_init:
                    if not self.local_run:
                        logger.info("\tDrawing Image to EPD")
                        self.run_epd(self.draw_to_epd, EPD_DRAW_TIMEOUT)
                        # A partial update wakes the panel itself, and leaves it
                        # needing a fresh init before the next full refresh
                        if self.ds.partial_update or self.ds.sleep_epd:
                            logger.info("\tSleeping EPD")
                            self.run_epd(self.epd.sleep, EPD_DRAW_TIMEOUT)
                            self.did_epd_init = False
                    else:
                        logger.info("\tSaving Image Locally")
                        self.save_local_file()

                self.plan_song_check()

                # Look @ start variable above. find out how long it takes to compute our image
                stop = time()

                self.time_elapsed = stop - start
                remaining_time = sec_left - self.time_elapsed
                # Update the whole screen every 3 minutes
                logger.info("\t%.2f\tseconds per loop\tsleeping for %d seconds", round(self.time_elapsed, 2), int(remaining_time/1+120))
                if not self.ds.partial_update:
                    self.wait(2+remaining_time+120)
                else:
                    # Create new time image, push to display, full update after 2 partials
                    partial_update_count = 0
                    while partial_update_count < 3:
                        date = dt.now()
                        sec_left = 62 - int(date.strftime("%S"))

                        if partial_update_count < 2:
                            logger.info("\t%s sleep, partial_update", round(sec_left, 2))
                            woken = self.wait(sec_left)
                        else:
                            logger.info("\t%.2f\tseconds per loop\tsleeping for %d seconds", round(self.time_elapsed, 2), int(remaining_time/1+120))
                            woken = self.wait(sec_left-self.time_elapsed)
                        if woken:
                            break

                        if partial_update_count < 2:
                            new_time_str = self.get_time_str()
                            if new_time_str != time_str:
                                time_str = new_time_str
                                logger.info("\ttime_str:%s", time_str)
                                self.push_time(time_str)
                        partial_update_count += 1
            except Exception as e:
                logger.exception("tick_tock iteration failed: %s — sleeping 30s and retrying", e)
                sleep(30)

    def build_image(self, time_str: Optional[str] = None) -> None:
        """
        This function builds the image for the ePaper display by drawing Spotify information, weather, date/time, and borders.
        It handles the information for two Spotify users or album art display and dark mode.

        Args:
            time_str (Optional[str]): The time string to be displayed. If not provided, the current time is used.
        """
        for user in filter(None, (self.spotify_user_1, self.spotify_user_2)):
            user.pick_up_reauth()
        self.update_login_server()
        self.set_weather_and_sunset_info()
        time_str = self.get_time_str(time_str)
        self.image_obj.draw_date_time_temp(self.weather_info, time_str, self.get_reauth_warning_days())
        self.image_obj.draw_border_lines()
        self.handle_spotify_user_1()
        self.handle_spotify_user_2_or_album_art_display()
        self.handle_dark_mode()

    def set_weather_and_sunset_info(self) -> None:
        """
        This function sets self.weather_info and self.sunset_info 
        If the information is not already available, it calls the respective functions to set them.
        """
        if not self.weather_info:
            self.set_weather()
        if not self.sunset_info:
            self.set_sunset_info()

    def get_time_str(self, time_str: Optional[str] = None) -> str:
        """
        This function returns a time string. If no time string is provided, it generates one based on the current time.

        Args:
            time_str (Optional[str]): The time string to be returned. If not provided, the current time is used.

        Returns:
            str: The time string.
        """
        if not time_str:
            date = dt.now()
            time_str = date.strftime("%-H:%M") if self.ds.twenty_four_hour_clock else date.strftime("%-I:%M") + date.strftime("%p").lower()
        return time_str

    def handle_spotify_user_1(self) -> None:
        """
        This function handles the information for Spotify User 1.
        It retrieves the Spotify information for User 1 and draws the track info on the image.
        Wrapped in a try/except so a transient Spotify failure can't kill the loop.
        """
        if self.spotify_user_1 in self.logged_out:
            self.draw_login(self.spotify_user_1, on_right=self.ds.single_user and not self.ds.album_art_right_side)
            return
        self.old_album_name1, self.old_image_link = self.album_name_1, self.track_image_link
        try:
            self.track_1, self.artist_1, self.time_since_1, self.ctx_type_1, self.ctx_title_1, self.track_image_link, self.album_name_1 = self.spotify_user_1.get_spotipy_info()
        except Exception as e:
            logger.exception("handle_spotify_user_1 swallowed: %s", e)
            self.track_1, self.artist_1, self.time_since_1 = "—", "Spotify unavailable", ""
            self.ctx_type_1, self.ctx_title_1, self.track_image_link, self.album_name_1 = "", "", None, ""
        x_spot_info = 5 if (self.ds.single_user and self.ds.album_art_right_side) or not self.ds.single_user else 207
        y_spot_info = 26
        self.draw_track_info(self.track_1, self.artist_1, self.ctx_type_1, self.ctx_title_1, x_spot_info, y_spot_info, self.spotify_user_1, self.time_since_1)

    def handle_spotify_user_2_or_album_art_display(self) -> None:
        """
        This function handles the information for Spotify User 2 or album art display.
        If there is a single user, it calls the function to handle album art display.
        Otherwise, it retrieves the Spotify information for User 2 and draws the track info on the image.

        Args:
            time_str (str): The time string to be displayed.
        """
        if self.spotify_user_2 in self.logged_out:
            self.draw_login(self.spotify_user_2, on_right=True)
        elif not self.ds.single_user:
            try:
                track_2, artist_2, time_since_2, ctx_type_2, ctx_title_2, _, _ = self.spotify_user_2.get_spotipy_info()
            except Exception as e:
                logger.exception("handle_spotify_user_2 swallowed: %s", e)
                track_2, artist_2, time_since_2, ctx_type_2, ctx_title_2 = "—", "Spotify unavailable", "", "", ""
            self.draw_track_info(track_2, artist_2, ctx_type_2, ctx_title_2, 207, 26, self.spotify_user_2, time_since_2)
        else:
            self.handle_album_art_display()

    def handle_album_art_display(self) -> None:
        """
        This function handles the album art display. 
        It determines the positions for the album and context based on the album art side. 
        If detailed weather forecast is enabled, it handles that. 
        Otherwise, it draws the album context. 
        Finally, it handles the album art.

        Args:
            time_str (str): The time string to be displayed.
        """
        album_pos = (201, 0) if self.ds.album_art_right_side else (0, 0)
        if self.logged_out:
            self.handle_logged_out_album(album_pos)
            return
        context_pos = (227, 204) if self.ds.album_art_right_side else (25, 204)
        if self.ds.detailed_weather_forecast:
            self.handle_detailed_weather_forecast(context_pos)
        else:
            self.image_obj.draw_spot_context("show" if self.spotify_user_1.is_podcast else "album", self.album_name_1, context_pos[0], context_pos[1])
        self.handle_album_art(album_pos)

    def handle_logged_out_album(self, album_pos: Tuple[int, int]) -> None:
        """
        Fills the album's half of the screen while the only user is logged out:
        the forecast if it's enabled, otherwise the "no album art" image.
        """
        self.draw_detailed_weather = self.ds.detailed_weather_forecast
        self.image_obj.set_weather_mode(self.draw_detailed_weather)
        if self.draw_detailed_weather:
            self.set_four_hour_forecast()
            self.image_obj.draw_detailed_weather_border()
            self.image_obj.draw_forecast_title()
            self.image_obj.draw_detailed_weather_information(self.four_hour_forecast)
        else:
            self.ensure_na_album_art()
            self.image_obj.draw_album_image(self.flip_to_dark, "NA.png", "Icons/album_na/", album_pos)

    def handle_detailed_weather_forecast(self, context_pos: Tuple[int, int]) -> None:
        """
        This function handles the detailed weather forecast. 
        It determines whether to draw the detailed weather based on the time since the last song was played. 
        If detailed weather is to be drawn, it sets the weather mode, retrieves the four hour forecast if not already available, 
        and draws the detailed weather information. 
        Otherwise, it draws the album context.

        Args:
            context_pos (Tuple[int, int]): The position to draw the album context if detailed weather is not to be drawn.
        """
        self.draw_detailed_weather = (
            "is listening to" in self.time_since_1 and self.ds.minutes_idle_until_detailed_weather == 0
            or "minute" in self.time_since_1 and self.ds.minutes_idle_until_detailed_weather <= int(re.search(r'\d+', self.time_since_1).group())
            or "hour" in self.time_since_1 and self.ds.minutes_idle_until_detailed_weather <= int(re.search(r'\d+', self.time_since_1).group()) * 60
            or "day" in self.time_since_1 and self.ds.minutes_idle_until_detailed_weather <= int(re.search(r'\d+', self.time_since_1).group()) * 1440
        )
        self.image_obj.set_weather_mode(self.draw_detailed_weather)
        if self.draw_detailed_weather:
            self.set_four_hour_forecast()
            self.image_obj.draw_detailed_weather_border()
            self.image_obj.detailed_weather_album_name(self.album_name_1, self.spotify_user_1.is_podcast)
            self.image_obj.draw_detailed_weather_information(self.four_hour_forecast)
        else:
            self.image_obj.draw_spot_context("show" if self.spotify_user_1.is_podcast else "album", self.album_name_1, context_pos[0], context_pos[1])

    def handle_album_art(self, album_pos: Tuple[int, int]) -> None:
        """
        This function handles the album art. 
        It determines whether to get new album art based on whether the album name has changed or new album art is needed. 
        If new album art is needed and a track image link is available, it retrieves the album art. 
        It then determines the image file name based on whether a track image link is available. 
        If no track image link is available, it logs a warning. 
        It then draws the album image, date/time/temp, and border lines.

        Args:
            time_str (str): The time string to be displayed.
            album_pos (Tuple[int, int]): The position to draw the album image.
        """
        # Episodes of one show can each have their own cover
        self.get_new_album_art = self.old_album_name1 != self.album_name_1 or self.old_image_link != self.track_image_link or self.get_new_album_art
        got_new_album_art = False
        if self.get_new_album_art and self.track_image_link:
            got_new_album_art = self.misc.get_album_art(self.track_image_link)
            if got_new_album_art:
                self.get_new_album_art = False
        image_file_name = "NA.png" if not self.track_image_link else None
        image_file_path = "Icons/album_na/" if not self.track_image_link else "cache/album_art/"
        if not self.track_image_link:
            logger.warning("No album art found, drawing NA.png")
            self.ensure_na_album_art()
        self.image_obj.draw_album_image(self.flip_to_dark, image_file_name=image_file_name, image_file_path=image_file_path, pos=album_pos, convert_image=got_new_album_art or not self.track_image_link)

    def ensure_na_album_art(self) -> None:
        """
        Generates cache/album_art/NA_resize.PNG and NA_thumbnail.PNG from
        Icons/album_na/NA.png if missing, mirroring the resize step that
        real downloaded album art gets via Misc.get_album_art(). Without
        this, dithering the "no album art" fallback fails since those
        derived files are only ever produced by the download path.
        """
        na_resize = "cache/album_art/NA_resize.PNG"
        na_thumbnail = "cache/album_art/NA_thumbnail.PNG"
        if os.path.exists(na_resize) and os.path.exists(na_thumbnail):
            return
        os.makedirs("cache/album_art", exist_ok=True)
        try:
            shutil.copyfile("Icons/album_na/NA.png", "cache/album_art/NA.png")
        except OSError as e:
            logger.error("Failed to stage NA.png for resizing: %s", e)
            return
        self.misc.resize_image("NA.png")
        self.misc.resize_image("NA.png", (46, 46))

    def handle_dark_mode(self) -> None:
        """
        This function handles the dark mode of the display. 
        If flip_to_dark is True, it calls the function to flip the display to dark mode.
        """
        if self.flip_to_dark:
            self.image_obj.dark_mode_flip()

    def draw_track_info(self, track: str, artist: str, ctx_type: str, ctx_title: str, x: int, y: int, spotify_user: SpotifyUser, time_since: str) -> None:
        """
        Draws the track information on the ePaper display.

        Parameters:
        - track (str): The name of the track.
        - artist (str): The name of the artist.
        - ctx_type (str): The context type of the track (e.g., album, playlist).
        - ctx_title (str): The title of the context.
        - x (int): The x-coordinate of the starting position.
        - y (int): The y-coordinate of the starting position.
        - spotify_user (User): The Spotify user object.
        - time_since (str): The time since the track was played.
        """
        ctx_type_is_album = ctx_type in ("album", "show")  # named elsewhere on the screen already
        track_line_count, track_text_size = self.image_obj.draw_track_text(track, x, y)
        y = 210 if ctx_type_is_album else 190
        self.image_obj.draw_artist_text(artist, track_line_count, track_text_size, x, y)
        if not ctx_type_is_album:
            self.image_obj.draw_spot_context(ctx_type, ctx_title, x + 20, 204)

        name_width, name_height = self.image_obj.draw_name(spotify_user.name, x + 3, 0)
        self.image_obj.draw_user_time_ago(time_since, x + 13 + name_width, name_height // 2)

    def get_time_from_date_time(self) -> Tuple[int, str]:
        """
        Return time information from datetime including seconds, time, date, and the current_minute of update.

        Returns:
            sec_left (int): used to know how long we should sleep for before next update on the current_minute
            time_str (str): time text to be displayed
        """
        date = dt.now() + timedelta(seconds=self.time_elapsed)
        am_pm = date.strftime("%p")
        hour = int(date.strftime("%-H"))
        new_min = int(date.strftime("%M")[-1])

        # Here we make some considerations so the screen isn't updated too frequently
        # We air on the side of caution, and would rather add an additional current_minute than shrink by a current_minute
        if self.old_time and (5 < hour < 24):
            # 6:00am - 11:59pm update screen every 3 mins
            while int(abs(self.old_time - new_min)) < 3:
                date = dt.now() + timedelta(seconds=self.time_elapsed)
                new_min = int(date.strftime("%M")[-1])
                sleep(0.5)
        # 12:00am - 1:59am update screen every 5 mins at least
        elif self.old_time and hour < 2:
            while int(abs(self.old_time - new_min)) < 5:
                date = dt.now() + timedelta(seconds=self.time_elapsed)
                new_min = int(date.strftime("%M")[-1])
                sleep(0.5)
        # 2:00am - 5:59am check time every 15ish minutes, granularity here is not paramount
        sec_left = 60 - int(date.strftime("%S"))

        time_str = date.strftime("%-H:%M") if self.ds.twenty_four_hour_clock else date.strftime("%-I:%M") + am_pm.lower()
        return sec_left, time_str
