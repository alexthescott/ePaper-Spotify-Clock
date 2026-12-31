"""The weather outside, from OpenWeather."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from time import time
from typing import Any, Dict, List, NamedTuple, Optional, Tuple, Union

import requests

from lib.clock_logging import logger
from lib.display_settings import display_settings
from lib.overnight import Forecast
from lib.schedule import DARK_AFTER_SUNSET_SECONDS

GEOCODING_URL = "https://api.openweathermap.org/geo/1.0/zip"


class Temperatures(NamedTuple):
    """Each is "NA" while it's unknown."""
    now: Union[int, str]
    high: Union[int, str]
    low: Union[int, str]


NO_TEMPERATURES = Temperatures("NA", "NA", "NA")

SunsetTime = Tuple[Optional[int], Optional[int]]  # hour and minute
HourlyForecast = Dict[str, Dict[str, Union[int, str]]]  # {"7PM": {"temp": 60, "desc_icon_id": "02n"}}


def is_dark_out(sunset: Optional[SunsetTime]) -> bool:
    if sunset is None or None in sunset:
        logger.error("The time of sunset isn't known")
        return False
    now = datetime.now()
    return now.hour < display_settings.night_end_hour or (now.hour, now.minute) >= tuple(sunset)


class Feed:
    """
    One kind of OpenWeather reply. The latest is kept, to be used again while
    it's fresh, and for as long as it takes when OpenWeather can't be reached.
    """
    FRESH_SECONDS = 14 * 60  # just under how often the clock asks for the weather

    def __init__(self, name: str, url: str, cache_path: Optional[str] = None):
        """cache_path is for replies that are still useful after a restart."""
        self.name, self.url, self.cache_path = name, url, cache_path
        self.query, self.fetched_at, self.reply = "", 0.0, None

    def get(self, query: str, key: str) -> Optional[Dict[str, Any]]:
        """The latest reply to this query, or None if there has never been one."""
        if self.query != query:
            self.query, self.fetched_at, self.reply = query, 0.0, None
            self._load()
        if not 0 <= time() - self.fetched_at < self.FRESH_SECONDS:
            self._fetch(key)
        return self.reply

    def _fetch(self, key: str) -> None:
        try:
            response = requests.get(f"{self.url}?{self.query}&appid={key}", timeout=20)
            response.raise_for_status()
            self.reply, self.fetched_at = response.json(), time()
        except requests.exceptions.RequestException as e:
            logger.error("OpenWeather request failed: %s", redact(e, key))
            return
        logger.info("%s API response: %s", self.name, response.status_code)
        self._save()

    def _load(self) -> None:
        if not self.cache_path:
            return
        try:
            with open(self.cache_path, encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, json.JSONDecodeError):
            return
        if saved.get("query") == self.query:
            self.reply, self.fetched_at = saved["reply"], saved["fetched_at"]

    def _save(self) -> None:
        if not self.cache_path:
            return
        text = json.dumps({"query": self.query, "fetched_at": self.fetched_at, "reply": self.reply})
        try:
            with open(self.cache_path, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            logger.error("Failed to write %s: %s", self.cache_path, e)


def redact(error: Exception, key: str) -> str:
    """requests puts the full URL, API key included, in its error messages."""
    return str(error).replace(key, "<ow_key>")


class Weather:
    def __init__(self) -> None:
        self.ds = display_settings
        self.key = self._load_key()
        self.now = Feed("Current Local Weather", "https://api.openweathermap.org/data/2.5/weather")
        self.five_days = Feed("Local Weather Forecast", "https://api.openweathermap.org/data/2.5/forecast", "cache/local_weather_forecast.json")
        self.one_call = Feed("One Call", "https://api.openweathermap.org/data/3.0/onecall", "cache/one_call_response.json")
        self.zipcode = self.ds.zip_code
        self.lat_long: Tuple[Optional[float], Optional[float]] = (None, None)
        self.locate()

    @staticmethod
    def _load_key() -> str:
        with open("config/keys.json", encoding="utf-8") as f:
            key = json.load(f).get("ow_key")
        if not key:
            raise ValueError("OpenWeather API key not found in keys.json")
        return key

    # ---- Where the clock is ----------------------------------------------------------------------
    def locate(self) -> bool:
        """
        Looks up whatever part of the location is still unknown. Called again
        on each weather refresh, so booting without a network isn't permanent.
        """
        if self.zipcode is None:
            self.zipcode = self._zip_code_from_ip()
        if self.zipcode is not None and None in self.lat_long:
            self.lat_long = self._geocode(self.zipcode)
        return None not in self.lat_long

    @staticmethod
    def _zip_code_from_ip() -> Optional[str]:
        for url, field in (("http://ip-api.com/json/", "zip"), ("https://ipinfo.io/json", "postal")):
            try:
                zip_code = requests.get(url, timeout=10).json().get(field)
            except requests.exceptions.RequestException:
                logger.error("Failed to get zipcode from %s", url)
                continue
            if zip_code:
                return zip_code
        return None

    def _geocode(self, zip_code: str) -> Tuple[Optional[float], Optional[float]]:
        try:
            place = requests.get(f"{GEOCODING_URL}?zip={zip_code}&appid={self.key}", timeout=10).json()
        except requests.exceptions.RequestException as e:
            logger.error("Failed to get lat/long from %s: %s", GEOCODING_URL, redact(e, self.key))
            return None, None
        return place.get("lat"), place.get("lon")

    # ---- What the clock shows --------------------------------------------------------------------
    def _ask(self, *feeds: Feed) -> List[Optional[Dict[str, Any]]]:
        """Each feed's latest reply. They're fetched at the same time, since most of that is waiting."""
        units = "metric" if self.ds.metric_units else "imperial"
        query = f"lat={self.lat_long[0]}&lon={self.lat_long[1]}&units={units}"
        if len(feeds) == 1:
            return [feeds[0].get(query, self.key)]
        with ThreadPoolExecutor(len(feeds)) as pool:
            return list(pool.map(lambda feed: feed.get(query, self.key), feeds))

    def get_current_temperature_info(self) -> Temperatures:
        """
        The temperature now, and the coming days' high and low.

        Fun Fact:
            America is a strange country with broken metric promises
            https://en.wikipedia.org/wiki/Metric_Conversion_Act
            https://www.geographyrealm.com/the-only-metric-highway-in-the-united-states/
        """
        if not self.locate():
            return NO_TEMPERATURES
        feeds = [self.now, self.five_days]
        if self.ds.use_one_call_api and self.ds.detailed_weather_forecast:
            feeds.append(self.one_call)  # not needed here, but it will be soon
        now, forecast, *_ = self._ask(*feeds)
        if not now:
            return NO_TEMPERATURES
        temperature = round(now["main"]["feels_like"])
        if not forecast:
            return Temperatures(temperature, "NA", "NA")
        hours = [hour["main"] for hour in forecast["list"]]
        return Temperatures(
            temperature,
            high=max([temperature] + [round(max(hour["feels_like"], hour["temp_min"])) for hour in hours]),
            low=min([temperature] + [round(min(hour["feels_like"], hour["temp_max"])) for hour in hours]))

    def get_sunset_info(self) -> SunsetTime:
        """When it's dark enough for dark mode: a while after sunset."""
        if not self.locate():
            return None, None
        now, = self._ask(self.now)
        if not now:
            return None, None
        dark = datetime.fromtimestamp(int(now["sys"]["sunset"]) + DARK_AFTER_SUNSET_SECONDS)
        return dark.hour, dark.minute

    def get_four_hour_forecast(self) -> Optional[HourlyForecast]:
        """The next four forecasts: every other hour from One Call, or else every third hour."""
        if not self.locate():
            return None
        if self.ds.use_one_call_api:
            reply, = self._ask(self.one_call)
            if not reply:
                return None
            hours = reply["hourly"]
            first = 0 if datetime.fromtimestamp(hours[0]["dt"]).hour == datetime.now().hour else 2
            return {self._hour(hour["dt"]): self._temperature_and_icon(hour["feels_like"], hour) for hour in hours[first:first + 8:2]}
        reply, = self._ask(self.five_days)
        if not reply:
            return None
        return {self._hour(hour["dt"]): self._temperature_and_icon(hour["main"]["feels_like"], hour) for hour in reply["list"][:4]}

    def _hour(self, timestamp: int) -> str:
        hour = datetime.fromtimestamp(timestamp)
        return hour.strftime("%H") if self.ds.twenty_four_hour_clock else hour.strftime("%I%p").lstrip("0")

    @staticmethod
    def _temperature_and_icon(temperature: float, hour: Dict[str, Any]) -> Dict[str, Union[int, str]]:
        return {"temp": round(temperature), "desc_icon_id": hour["weather"][0]["icon"]}

    def get_forecast(self, day: date) -> Optional[Forecast]:
        """A day's high, low and conditions for the night screen, or None if there's no forecast for it."""
        if not self.locate():
            return None
        found = self._one_call_day(day) if self.ds.use_one_call_api else self._five_days_day(day)
        if not found:
            return None
        high, low, weather, sunrise = found
        sunrise = datetime.fromtimestamp(sunrise)
        return Forecast(
            day="Today" if day == date.today() else "Tomorrow",
            high=round(high), low=round(low),
            icon=weather["icon"][:2], description=weather["description"].capitalize(),
            sunrise=sunrise.strftime("%-H:%M") if self.ds.twenty_four_hour_clock else sunrise.strftime("%-I:%M%p").lower())

    def _one_call_day(self, day: date) -> Optional[tuple]:
        reply, = self._ask(self.one_call)
        for forecast in (reply or {}).get("daily", []):
            if date.fromtimestamp(forecast["dt"]) == day:
                return forecast["temp"]["max"], forecast["temp"]["min"], forecast["weather"][0], forecast["sunrise"]
        return None

    def _five_days_day(self, day: date) -> Optional[tuple]:
        now, forecast = self._ask(self.now, self.five_days)
        if not now or not forecast:
            return None
        hours = [hour for hour in forecast["list"] if date.fromtimestamp(hour["dt"]) == day]
        if not hours:
            return None
        midday = min(hours, key=lambda hour: abs(datetime.fromtimestamp(hour["dt"]).hour - 13))
        return (max(hour["main"]["temp_max"] for hour in hours), min(hour["main"]["temp_min"] for hour in hours),
                midday["weather"][0],  # stands for the whole day
                now["sys"]["sunrise"])  # today's, which is within a minute or two
