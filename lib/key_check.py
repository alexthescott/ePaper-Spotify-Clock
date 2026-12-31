"""Tries out new Spotify and OpenWeather keys, so a typo is caught on the phone."""
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List

import requests

from lib.clock_logging import logger
from lib.settings_file import SPOTIFY_FIELDS, WEATHER_FIELD, Form
from lib.weather import GEOCODING_URL

SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
WEATHER_URL = "https://api.openweathermap.org/data/2.5/weather"
TIMEOUT_SECONDS = 15

Mistakes = Dict[str, str]  # what's wrong, by field


def _is_plain(key: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9_-]+", key) is not None


def check_spotify(whose: str, client_id: str, secret: str) -> Mistakes:
    id_field, secret_field = SPOTIFY_FIELDS[whose]
    for field, key in ((id_field, client_id), (secret_field, secret)):
        if not _is_plain(key):
            return {field: "That has characters a key can't have. Copy it again."}
    try:
        response = requests.post(
            SPOTIFY_TOKEN_URL, data={"grant_type": "client_credentials"}, auth=(client_id, secret), timeout=TIMEOUT_SECONDS)
    except requests.exceptions.RequestException as e:
        logger.error("Couldn't check a Spotify key: %s", type(e).__name__)
        return {id_field: "The clock couldn't reach Spotify. Try again in a minute."}
    if response.ok:
        return {}
    if response.status_code not in (400, 401):
        return {id_field: f"Spotify is having trouble (error {response.status_code}). Try again in a minute."}
    # Spotify says "Failed to get client" about an unknown ID, and "Invalid client" about a wrong secret
    if "failed to get client" in response.text.lower():
        return {id_field: "Spotify doesn't know this Client ID. Copy it again from the dashboard."}
    return {secret_field: "Spotify didn't accept this secret. In the dashboard, tap View client secret and copy it again."}


def check_weather(key: str, zip_code: str) -> Mistakes:
    if not _is_plain(key):
        return {WEATHER_FIELD: "That has characters a key can't have. Copy it again."}
    url, query = (GEOCODING_URL, {"zip": zip_code}) if zip_code else (WEATHER_URL, {"lat": 0, "lon": 0})
    try:
        response = requests.get(url, params={**query, "appid": key}, timeout=TIMEOUT_SECONDS)
    except requests.exceptions.RequestException as e:
        logger.error("Couldn't check the OpenWeather key: %s", type(e).__name__)  # the full error includes the key
        return {WEATHER_FIELD: "The clock couldn't reach OpenWeather. Try again in a minute."}
    if response.ok:
        return {}
    if response.status_code == 401:
        return {WEATHER_FIELD: "OpenWeather didn't accept this key. A new key can take a couple of hours to start working."}
    if response.status_code == 404 and zip_code:
        return {"zip_code": f"OpenWeather doesn't know the zip code {zip_code}."}
    return {WEATHER_FIELD: f"OpenWeather is having trouble (error {response.status_code}). Try again in a minute."}


def check_keys(keys: Form, people: List[str], weather: bool, zip_code: str) -> Mistakes:
    """Checks these people's Spotify keys, and maybe the weather key, all at the same time."""
    checks = [(check_spotify, whose, *(keys[field] for field in SPOTIFY_FIELDS[whose])) for whose in people]
    if weather:
        checks.append((check_weather, keys[WEATHER_FIELD], zip_code))
    mistakes: Mistakes = {}
    with ThreadPoolExecutor(3) as pool:
        for found in pool.map(lambda check: check[0](*check[1:]), checks):
            mistakes.update(found)
    return mistakes
