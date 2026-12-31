import json

from lib.clock_logging import logger
from lib.schedule import NIGHT_END_HOUR, NIGHT_START_HOUR

# Where Spotify sends a phone after login (served from docs/ by GitHub Pages).
# Must match a redirect URI in the Spotify app's settings exactly.
DEFAULT_REAUTH_PAGE = "https://alexthescott.github.io/ePaper-Spotify-Clock/"


class DisplaySettings:
    """What config/display_settings.json says, checked for mistakes."""
    def __init__(self):
        try:
            with open("config/display_settings.json", encoding="utf-8") as f:
                settings = json.load(f)
        except FileNotFoundError as exc:
            raise FileNotFoundError(
                "config/display_settings.json not found — run `make setup` or restore it from git"
            ) from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"config/display_settings.json is not valid JSON: {exc}") from exc

        self.load_main_settings(settings["main_settings"])
        self.load_single_user_settings(settings["single_user_settings"])
        self.load_clock_names(settings["clock_names"])
        self.load_weather_settings(settings["weather_settings"])
        # The rest are optional
        night = settings.get("night_settings", {})
        self.night_start_hour = night.get("start_hour", NIGHT_START_HOUR)
        self.night_end_hour = night.get("end_hour", NIGHT_END_HOUR)
        self.settings_page = settings.get("phone_settings", {}).get("settings_page", True)
        # for people hosting their own copy of docs/
        self.reauth_page = settings.get("spotify_settings", {}).get("reauth_page", DEFAULT_REAUTH_PAGE)

    def load_main_settings(self, main_settings: dict) -> None:
        # switch to dark mode a while after sunset, see lib/schedule.py
        self.sunset_flip = main_settings["sunset_flip"]
        self.always_dark_mode = main_settings["always_dark_mode"]
        # am/pm or 24 hour clock
        self.twenty_four_hour_clock = main_settings["twenty_four_hour_clock"]
        self.time_on_right = main_settings["time_on_right"]
        # it is not recommended to set sleep_epd to False as it might damage the display
        self.sleep_epd = main_settings["sleep_epd"]
        self.four_gray_scale = main_settings["four_gray_scale"]
        # Use WaveShare's 4in2epd.py or 4in2epdv2.py
        self.use_epd_lib_V2 = main_settings["use_epd_libV2"]

        # The V2 display changes the time every minute between full refreshes,
        # see lib/panel.py. V1 only does full refreshes.
        self.partial_update = self.use_epd_lib_V2

        if self.sunset_flip and self.always_dark_mode:
            logger.warning("You have both sunset_flip and always_dark_mode enabled, always_dark_mode supersedes sunset_flip")

    def load_single_user_settings(self, single_user_settings: dict) -> None:
        # show two Spotify users or one Spotify user + AlbumArt or Weather Info
        self.single_user = single_user_settings["enable_single_user"]
        # if single_user is enabled, decide which side the album art should go on
        self.album_art_right_side = single_user_settings["album_art_right_side"]

    def load_clock_names(self, clock_names: dict) -> None:
        self.name_1 = clock_names["name_1"]
        self.name_2 = clock_names["name_2"]

    def load_weather_settings(self, weather_settings: dict) -> None:
        self.zip_code = str(weather_settings["zip_code"]) if weather_settings["zip_code"] else None
        self.metric_units = weather_settings["metric_units"]
        self.detailed_weather_forecast = weather_settings["detailed_weather_forecast"]
        self.minutes_idle_until_detailed_weather = weather_settings["minutes_idle_until_detailed_weather"]
        self.use_one_call_api = weather_settings["use_one_call_api"]

        if self.zip_code and (not self.zip_code.isdigit() or len(self.zip_code) != 5):
            raise ValueError("Zip code must be a 5 digit number")


display_settings = DisplaySettings()
