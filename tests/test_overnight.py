"""The moon screen shown from 2am to 6am."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import ImageChops, ImageFilter

from lib.clock import Clock
from lib.draw import Draw
from lib.overnight import Today, draw_overnight, moon_name, moon_phase, render_moon
from lib.stars import CATALOG, altitude_azimuth, visible_stars
from lib.weather import Weather

TODAY = Today(high=63, low=54, icon="10", description="Moderate rain", sunrise="6:50am")
SAN_DIEGO, SYDNEY = (32.72, -117.16), (-33.87, 151.21)
NIGHT = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)  # 2am in San Diego


@pytest.mark.parametrize("when, phase, name", [  # published times, UTC
    (datetime(2024, 4, 8, 18, 21), 0.0, "New moon"),  # total solar eclipse
    (datetime(2025, 3, 14, 6, 55), 0.5, "Full moon"),  # total lunar eclipse
    (datetime(2000, 1, 6, 18, 14), 0.0, "New moon"),
    (datetime(2000, 1, 21, 4, 40), 0.5, "Full moon"),
])
def test_phase_matches_real_moons(when, phase, name):
    found = moon_phase(when.replace(tzinfo=timezone.utc))
    assert min(abs(found - phase), 1 - abs(found - phase)) < 0.005  # about 3.5 hours
    assert moon_name(found) == name


def test_the_right_side_is_lit():
    def halves(phase):
        moon = render_moon(100, phase)
        return sum(moon.crop((0, 0, 50, 100)).tobytes()), sum(moon.crop((50, 0, 100, 100)).tobytes())
    left, right = halves(0.25)
    assert right > 3 * left  # waxing, as seen from the northern hemisphere
    left, right = halves(0.75)
    assert left > 3 * right


@pytest.mark.parametrize("location", [SAN_DIEGO, SYDNEY, (None, None)])
@pytest.mark.parametrize("today", [TODAY, None])
def test_uses_only_shades_the_display_has(today, location):
    draw = Draw()
    draw_overnight(draw, datetime(2026, 12, 31, 2), today, location)
    assert set(draw.get_image_obj().tobytes()) <= {0x00, 0x80, 0xC0, 0xFF}


def test_long_words_stay_on_screen():
    draw = Draw()
    width = draw.image_draw.textlength
    draw_overnight(draw, datetime(2026, 9, 23, 2), Today(-12, -18, "11", "Thunderstorm with heavy drizzle", "12:50pm"), SAN_DIEGO)
    assert width("Wednesday", font=draw.DSfnt32) < 190 and width("Waxing gibbous", font=draw.DSfnt32) < 190


@pytest.mark.parametrize("one_call", [True, False])
def test_forecast_is_for_the_coming_day(monkeypatch, one_call):
    now = datetime.now().replace(hour=13, minute=0)
    stamp = lambda day, hour: int((now + timedelta(days=day)).replace(hour=hour).timestamp())
    rain, sun = [{"icon": "10d", "description": "moderate rain"}], [{"icon": "01d", "description": "clear sky"}]
    weather = Weather()
    weather.ds = SimpleNamespace(use_one_call_api=one_call, twenty_four_hour_clock=False)
    for name in ("locate", "set_one_call_json", "set_local_weather_json", "set_local_weather_forecast_json"):
        monkeypatch.setattr(weather, name, lambda: True)
    weather.one_call_json = {"daily": [
        {"dt": stamp(-1, 12), "sunrise": stamp(-1, 6), "temp": {"max": 90, "min": 80}, "weather": sun},
        {"dt": stamp(0, 12), "sunrise": stamp(0, 6), "temp": {"max": 62.7, "min": 54.4}, "weather": rain}]}
    weather.local_weather_json = {"sys": {"sunrise": stamp(0, 6)}}
    weather.local_weather_forecast_json = {"list": [
        {"dt": stamp(0, 4), "main": {"temp_max": 55, "temp_min": 54.4}, "weather": sun},
        {"dt": stamp(0, 13), "main": {"temp_max": 62.7, "temp_min": 60}, "weather": rain},
        {"dt": stamp(1, 13), "main": {"temp_max": 90, "temp_min": 20}, "weather": sun}]}
    assert weather.get_today() == Today(63, 54, "10", "Moderate rain", "6:00am")


@pytest.mark.parametrize("forecast", [lambda: TODAY, MagicMock(side_effect=KeyError("daily"))])
def test_drawn_once_a_night_then_the_day_resumes(monkeypatch, forecast):
    class Stop(BaseException):
        pass
    now = [datetime(2026, 12, 31, 1, 56)]
    clock = Clock()
    clock.epd, clock.local_run = MagicMock(), False
    events = []

    def wait(seconds):
        now[0] += timedelta(seconds=max(seconds, 1))
        if now[0].hour >= 7:
            raise Stop

    def draw_to_epd():
        shot = clock.image_obj.get_image_obj()
        events.append((now[0].hour, "day" if shot.getpixel((399, 0)) else "night"))
        now[0] += timedelta(seconds=8)
    monkeypatch.setattr("lib.clock.dt", SimpleNamespace(now=lambda: now[0]))
    monkeypatch.setattr("lib.clock.time", lambda: now[0].timestamp())
    monkeypatch.setattr("lib.clock.sleep", wait)
    monkeypatch.setattr(clock, "pause", wait)
    monkeypatch.setattr(clock, "build_image", lambda time_str: None)
    monkeypatch.setattr(clock, "draw_to_epd", draw_to_epd)
    monkeypatch.setattr(clock, "push_time", lambda time_str: None)
    monkeypatch.setattr(clock.weather, "get_today", forecast)
    with pytest.raises(Stop):
        clock.tick_tock()

    kinds = [kind for _, kind in events]
    assert kinds.count("night") == 1
    assert kinds[0] == "day" and kinds[-1] == "day"
    assert all(hour in (1, 2) for hour, kind in events if kind == "night")
    assert clock.epd.Init_4Gray.call_count == len(events) == clock.epd.sleep.call_count


def star(hr):
    row = next(line for line in CATALOG.read_text().splitlines() if line.startswith(f"{hr},"))
    return [float(value) for value in row.split(",")[1:3]]


def test_stars_are_where_they_should_be():
    # The pole star stands due north, as high as the observer's latitude.
    altitude, azimuth = altitude_azimuth(*star(424), *SAN_DIEGO, NIGHT)
    assert abs(altitude - SAN_DIEGO[0]) < 1 and min(azimuth, 360 - azimuth) < 1.5
    # Sirius passes due south, at 90 - latitude + declination, near midnight on New Year.
    track = [altitude_azimuth(*star(2491), *SAN_DIEGO, NIGHT + timedelta(minutes=m)) for m in range(-240, 0)]
    highest = max(track)
    assert abs(highest[0] - (90 - 32.72 - 16.72)) < 0.1 and abs(highest[1] - 180) < 1
    assert 75 < 240 - track.index(highest) < 135  # crosses between 11:45pm and 12:45am


def test_sky_depends_on_the_place():
    here, there = (visible_stars(*place, NIGHT, 400, 224) for place in (SAN_DIEGO, SYDNEY))
    assert len(here) > 100 and len(there) > 100 and set(here) != set(there)
    assert all(0 <= x < 400 and 0 <= y < 224 for x, y, _ in here + there)


def test_east_is_left_when_facing_south():
    # Regulus is in the southeast at this hour and Sirius in the southwest
    assert altitude_azimuth(*star(3982), *SAN_DIEGO, NIGHT)[1] < 180 < altitude_azimuth(*star(2491), *SAN_DIEGO, NIGHT)[1]
    sirius = min(visible_stars(*SAN_DIEGO, NIGHT, 400, 224), key=lambda s: s[2])
    assert sirius[0] > 200


def test_moon_is_upside_down_in_the_south():
    shots = []
    for place in (SAN_DIEGO, SYDNEY):
        draw = Draw()
        draw_overnight(draw, NIGHT, TODAY, place)
        shots.append(draw.get_image_obj().crop((40, 50, 170, 174)).convert("L"))
    left_half = (0, 0, 60, 124)
    right_half = (70, 0, 130, 124)
    assert sum(shots[0].crop(left_half).tobytes()) > sum(shots[0].crop(right_half).tobytes())
    assert sum(shots[1].crop(left_half).tobytes()) < sum(shots[1].crop(right_half).tobytes())
    assert ImageChops.difference(*shots).getbbox()


@pytest.mark.parametrize("magnitude", [0, 2, 3, 4, 5])  # one of each size of star
@pytest.mark.parametrize("today", [TODAY, None])
def test_no_star_can_touch_the_text(monkeypatch, today, magnitude):
    """Fills the whole sky with stars, so this holds for any place and night."""
    def shot(now, stars):
        monkeypatch.setattr("lib.overnight.visible_stars", lambda *args: stars)
        draw = Draw()
        draw_overnight(draw, now, today, SAN_DIEGO)
        return draw.get_image_obj()
    everywhere = [(x, y, magnitude) for y in range(300) for x in range(400)]
    text_area = (206, 0, 400, 300)  # right of the moon
    for now in (datetime(2026, 9, 23, 2), datetime(2026, 12, 31, 2), datetime(2027, 1, 1, 2)):
        text = shot(now, []).crop(text_area)
        changed = ImageChops.difference(shot(now, everywhere).crop(text_area), text).point(lambda v: 255 if v else 0)
        assert changed.getbbox()  # there were stars
        if today:  # stars may sit on the forecast's top line, like a horizon, but not below it
            assert changed.getbbox()[3] <= 224
            text.paste(0, (0, 224, text.width, 227))
        near_text = text.point(lambda v: 255 if v else 0).filter(ImageFilter.MaxFilter(9))  # 4 pixels all round
        assert ImageChops.multiply(changed, near_text).getbbox() is None


@pytest.mark.parametrize("day", range(1, 8))
def test_only_a_large_centered_date_without_a_location(day):
    draw = Draw()
    draw_overnight(draw, datetime(2026, 9, 20 + day, 2), None, (None, None))
    left, top, right, bottom = draw.get_image_obj().getbbox()
    assert left >= 10 and right <= 390 and abs(left - (400 - right)) <= 12 and abs(top - (300 - bottom)) <= 12
    assert right - left > 250 and bottom - top > 130
