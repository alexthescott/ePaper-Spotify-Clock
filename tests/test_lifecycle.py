"""Booting offline, re-authorizing while running, and a display that hangs."""
import os
import stat
import subprocess
import sys
import time
from unittest.mock import MagicMock

import pytest
import requests

from lib.clock import Clock
from lib.display import run_or_exit
from lib.spotify_user import SpotifyUser
from lib.weather import Weather
from tests.conftest import REPO


def test_spotify_recovers_after_booting_offline(save_token):
    save_token(expires_in=-10)
    user = SpotifyUser("Me", single_user=True)
    assert user.login.sp is None

    save_token()
    user.get_spotipy_info()
    assert user.login.sp is not None


def test_weather_recovers_after_booting_offline(monkeypatch):
    weather = Weather()
    assert weather.get_current_temperature_info() == ("NA", "NA", "NA")

    response = MagicMock(status_code=200)
    response.json.return_value = {"lat": 1.0, "lon": 2.0, "main": {"feels_like": 70}, "list": []}
    monkeypatch.setattr(requests, "get", lambda url, timeout: response)
    assert weather.get_current_temperature_info() == (70, 70, 70)


def test_weather_errors_do_not_log_the_api_key(monkeypatch):
    logged = []
    monkeypatch.setattr("lib.weather.logger.error", lambda msg, *args: logged.append(msg % args))

    def fail(url, timeout):
        raise requests.exceptions.HTTPError(f"401 Client Error for url: {url}")
    monkeypatch.setattr(requests, "get", fail)
    weather = Weather()
    weather.lat_long = (1.0, 2.0)
    weather.get_current_temperature_info()
    assert logged and not any("DUMMY_OW_KEY" in line for line in logged)


def test_running_clock_picks_up_reauth(save_token):
    save_token(authorized_at=time.time() - 181 * 86400)
    clock = Clock()
    assert clock.logins.expiry_warning_days() == 0
    clock.users[0].login.needs_reauth = True

    save_token(authorized_at=time.time())  # what `make reauth` does, in another process
    clock.build_image()
    assert clock.logins.expiry_warning_days() is None


def test_expired_authorization_makes_no_more_requests(save_token):
    save_token()
    user = SpotifyUser("Me", single_user=True)
    user.login.sp = MagicMock()
    user.login.needs_reauth = True
    user.get_spotipy_info()
    user.login.sp.current_user_playing_track.assert_not_called()


def test_token_file_becomes_private_when_saved(save_token):
    save_token()
    os.chmod("cache/.authcache1", 0o644)
    handler = SpotifyUser("Me", single_user=True).login.oauth.cache_handler
    handler.save_token_to_cache(handler.get_cached_token())
    assert stat.S_IMODE(os.stat("cache/.authcache1").st_mode) == 0o600


def test_hung_display_ends_the_process():
    code = (
        "import time; from lib.display import run_or_exit\n"
        "run_or_exit(lambda: time.sleep(60), 0.2)\n"
        "print('survived')"
    )
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    result = subprocess.run([sys.executable, "-c", code], env=env, timeout=30, capture_output=True, text=True)
    assert result.returncode == 1
    assert "survived" not in result.stdout


def test_display_errors_reach_the_caller():
    def fail():
        raise OSError("SPI")
    with pytest.raises(OSError, match="SPI"):
        run_or_exit(fail, 5)


def test_reauth_accepts_secondary():
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    # --help after the flag exits before the server starts, once --secondary has parsed
    result = subprocess.run(
        [sys.executable, "-m", "lib.spotify_reauth", "--secondary", "--help"],
        env=env, timeout=30, capture_output=True, text=True,
    )
    assert result.returncode == 0
    assert "--secondary" in result.stdout
