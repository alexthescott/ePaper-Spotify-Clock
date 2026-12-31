"""
Guards the speed of every critical flow. Mostly by counting work, which is the
same on every computer; the time limits are generous, to catch only a flow
becoming many times slower. `make benchmark` gives real measurements.
"""
import io
import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from PIL import Image, ImageFont

from lib import album_art, overnight, stars
from lib.album_art import AlbumArt
from lib.clock import Clock
from lib.draw import Draw, login_code
from lib.panel import show_four_grays, to_four_gray_planes
from lib.spotify_user import SpotifyUser
from lib.weather import Weather

NIGHT = datetime(2026, 12, 31, 6, 47, tzinfo=timezone.utc)
SAN_DIEGO = (32.7157, -117.1611)


def best_ms(run, tries=5):
    """The best of a few tries, since the others were slowed by something else."""
    times = []
    for _ in range(tries):
        started = time.perf_counter()
        run()
        times.append((time.perf_counter() - started) * 1000)
    return min(times)


def reply(body):
    response = requests.Response()
    response.status_code = 200
    response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return response


def weather_reply(url):
    now = int(time.time())
    weather = [{"icon": "01d", "description": "clear"}]
    if "onecall" in url:
        return reply({"hourly": [{"dt": now + 3600 * i, "feels_like": 60, "weather": weather} for i in range(48)]})
    if "forecast" in url:
        return reply({"list": [{"dt": now, "main": {"feels_like": 60, "temp_min": 55, "temp_max": 65}, "weather": weather}]})
    return reply({"main": {"feels_like": 61}, "sys": {"sunset": now, "sunrise": now}})


@pytest.fixture
def weather():
    weather = Weather()
    weather.ds = MagicMock(use_one_call_api=True, detailed_weather_forecast=True, metric_units=False, twenty_four_hour_clock=False)
    weather.locate = lambda: True
    weather.lat_long = SAN_DIEGO
    return weather


def cover_file():
    file = io.BytesIO()
    Image.effect_noise((300, 300), 80).convert("RGB").save(file, "JPEG")
    return file.getvalue()


# ---- Weather refresh ----
def test_weather_replies_are_fetched_at_the_same_time(weather, monkeypatch):
    everyone_is_here = threading.Barrier(3, timeout=10)  # breaks if requests take turns

    def get(url, timeout):
        everyone_is_here.wait()
        return weather_reply(url)
    monkeypatch.setattr(requests, "get", get)
    assert weather.get_current_temperature_info().now == 61


def test_one_weather_refresh_serves_everything_on_the_screen(weather, monkeypatch):
    urls = []
    monkeypatch.setattr(requests, "get", lambda url, timeout: urls.append(url) or weather_reply(url))
    weather.get_current_temperature_info()
    assert len(urls) == 3
    weather.get_sunset_info()
    assert len(weather.get_four_hour_forecast()) == 4
    weather.get_current_temperature_info()
    assert len(urls) == 3


# ---- A new song, and the same one again ----
def test_a_song_that_is_still_playing_costs_no_image_work(monkeypatch):
    file, downloads, prepared = cover_file(), [], []
    monkeypatch.setattr(requests, "get", lambda link, timeout: downloads.append(link) or reply(file))
    real = album_art.to_four_grays
    monkeypatch.setattr(album_art, "to_four_grays", lambda image: prepared.append(1) or real(image))
    art = AlbumArt(four_grays=True)
    for _ in range(3):
        art.show("https://i/1")
    assert len(downloads) == 1 and len(prepared) == 2  # one for each size


def test_the_smallest_cover_that_fills_the_screen_is_downloaded():
    covers = [{"url": str(size), "width": size} for size in (640, 300, 64)]
    assert SpotifyUser._smallest_that_fills_the_screen(covers) == "300"
    assert SpotifyUser._smallest_that_fills_the_screen(covers[2:]) == "64"
    assert SpotifyUser._smallest_that_fills_the_screen([{"url": "unknown size"}]) == "unknown size"


def test_new_cover_is_quick(monkeypatch):
    file = cover_file()
    monkeypatch.setattr(requests, "get", lambda link, timeout: reply(file))
    art = AlbumArt(four_grays=True)
    links = iter(range(100))
    assert best_ms(lambda: art.show(f"https://i/{next(links)}")) < 100


# ---- The day's screen, and a minute's tick ----
def test_day_screen_is_quick(monkeypatch):
    clock = Clock()
    clock.weather, clock.weather_info, clock.sunset_info = MagicMock(), (63, 66, 54), (17, 0)
    monkeypatch.setattr(clock.users[0], "get_spotipy_info",
                        lambda: ("A Fairly Long Song Title", "The Example Artists", " is listening to", "playlist", "Mix", None, "Album"))

    def draw():
        clock.image_obj.clear_image()
        clock.build_image("4:20pm")
    assert best_ms(draw) < 100


def test_text_that_stays_on_screen_is_rendered_once(monkeypatch):
    rendered = []
    real = ImageFont.FreeTypeFont.getmask2
    monkeypatch.setattr(ImageFont.FreeTypeFont, "getmask2", lambda font, text, *args, **kwargs: rendered.append(text) or real(font, text, *args, **kwargs))
    draw = Draw()
    for _ in range(3):
        draw.draw_song("Only Rendered Once", "Someone", 5, 26, 190)
    assert sorted(rendered) == sorted(set(rendered)) and rendered


def test_tick_is_quick():
    draw = Draw()
    draw.draw_date_time_temp((63, 66, 54), "4:20pm")
    assert best_ms(lambda: draw.replace_time("4:21pm", False)) < 20


# ---- Sending to the display ----
def test_four_gray_image_is_sent_in_two_writes():
    epd = MagicMock()
    show_four_grays(epd, Image.new("L", (400, 300), 0xC0))
    assert [len(call.args[0]) for call in epd.send_data2.call_args_list] == [15000, 15000]
    epd.getbuffer_4Gray.assert_not_called()  # the driver's own way, a pixel at a time
    epd.TurnOnDisplay_4GRAY.assert_called_once()


@pytest.mark.parametrize("shade, first, second", [
    (0xFF, 1, 1), (0xC0, 0, 1), (0x80, 1, 0), (0x00, 0, 0),  # light mode's exact shades
    (0x3F, 0, 0), (0x7F, 1, 0), (32, 0, 0), (0xDF, 1, 1),  # and dark mode's, which aren't
])
def test_shades_become_the_bits_the_driver_would_send(shade, first, second):
    planes = to_four_gray_planes(Image.new("L", (8, 1), shade))
    assert planes == (bytes([255 * first]), bytes([255 * second]))


def test_preparing_an_image_for_the_display_is_quick():
    image = Image.effect_noise((400, 300), 90)
    assert best_ms(lambda: to_four_gray_planes(image)) < 20


# ---- The night screen ----
def test_night_screen_reads_the_sky_and_moon_once(monkeypatch):
    draw = Draw()
    overnight.draw_overnight(draw, NIGHT, None, SAN_DIEGO, "10:47pm")
    opened = []
    real_open, real_read = Image.open, Path.read_text
    monkeypatch.setattr(Image, "open", lambda file, *args: opened.append(file) or real_open(file, *args))
    monkeypatch.setattr(Path, "read_text", lambda path, *args, **kwargs: opened.append(path) or real_read(path, *args, **kwargs))
    overnight.draw_overnight(draw, NIGHT + timedelta(minutes=30), None, SAN_DIEGO, "11:17pm")
    assert not opened


def test_night_screen_is_quick():
    draw = Draw()
    minutes = iter(range(0, 1000, 30))
    assert best_ms(lambda: overnight.draw_overnight(draw, NIGHT + timedelta(minutes=next(minutes)), None, SAN_DIEGO, "10:47pm")) < 250


def test_finding_the_stars_is_quick():
    assert best_ms(lambda: stars.visible_stars(*SAN_DIEGO, NIGHT, 400, 224)) < 100


# ---- Logging in, and starting up ----
def test_login_code_is_made_once():
    login_code.cache_clear()
    for _ in range(3):
        Draw().draw_login_code("Me", "http://192.168.1.50:8080/", False, False)
    assert login_code.cache_info().misses == 1


def test_starting_up_leaves_the_qr_code_library_for_later():
    import subprocess
    code = f"import sys; sys.path.insert(0, {str(Path(__file__).resolve().parent.parent)!r}); import lib.clock; print('qrcode' in sys.modules)"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip().endswith("False")
