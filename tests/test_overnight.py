"""What the night screen looks like. When it shows is in test_night_mode.py."""
import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PIL import ImageChops, ImageFilter

from lib.draw import Draw
from lib.moon import moon_phase, render_moon
from lib.overnight import Forecast, draw_night_time, draw_overnight
from lib.stars import CATALOG, direction, make_star, sidereal_time, visible_stars
from lib.weather import Weather

TODAY = Forecast(day="Today", high=63, low=54, icon="10", description="Moderate rain", sunrise="6:50am")
SAN_DIEGO, SYDNEY = (32.72, -117.16), (-33.87, 151.21)
NIGHT = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)  # 2am in San Diego


@pytest.mark.parametrize("when, phase", [  # published times, UTC
    (datetime(2024, 4, 8, 18, 21), 0.0),  # total solar eclipse
    (datetime(2025, 3, 14, 6, 55), 0.5),  # total lunar eclipse
    (datetime(2000, 1, 6, 18, 14), 0.0),
    (datetime(2000, 1, 21, 4, 40), 0.5),
])
def test_phase_matches_real_moons(when, phase):
    found = moon_phase(when.replace(tzinfo=timezone.utc))
    assert min(abs(found - phase), 1 - abs(found - phase)) < 0.005  # about 3.5 hours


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
    draw_overnight(draw, datetime(2026, 9, 23, 2), Forecast("Tomorrow", -12, -18, "11", "Thunderstorm with heavy drizzle", "12:50pm"), SAN_DIEGO)
    assert width("Wednesday", font=draw.DSfnt32) < 190 and width("Sunrise 12:50pm", font=draw.DSfnt32) < 190


@pytest.mark.parametrize("day, expected", [
    (0, Forecast("Today", 63, 54, "10", "Moderate rain", "6:00am")),
    (1, Forecast("Tomorrow", 90, 20, "01", "Clear sky", "6:00am")),
    (9, None)])
@pytest.mark.parametrize("one_call", [True, False])
def test_forecast_is_for_the_day_asked_for(monkeypatch, one_call, day, expected):
    now = datetime.now().replace(hour=13, minute=0)
    stamp = lambda day, hour: int((now + timedelta(days=day)).replace(hour=hour).timestamp())
    rain, sun = [{"icon": "10d", "description": "moderate rain"}], [{"icon": "01d", "description": "clear sky"}]
    weather = Weather()
    weather.ds = SimpleNamespace(use_one_call_api=one_call, metric_units=False, twenty_four_hour_clock=False)
    weather.locate = lambda: True
    replies = {
        weather.one_call: {"daily": [
        {"dt": stamp(-1, 12), "sunrise": stamp(-1, 6), "temp": {"max": 90, "min": 80}, "weather": sun},
        {"dt": stamp(0, 12), "sunrise": stamp(0, 6), "temp": {"max": 62.7, "min": 54.4}, "weather": rain},
        {"dt": stamp(1, 12), "sunrise": stamp(1, 6), "temp": {"max": 90, "min": 20}, "weather": sun}]},
        weather.now: {"sys": {"sunrise": stamp(0, 6)}},
        weather.five_days: {"list": [
        {"dt": stamp(0, 4), "main": {"temp_max": 55, "temp_min": 54.4}, "weather": sun},
        {"dt": stamp(0, 13), "main": {"temp_max": 62.7, "temp_min": 60}, "weather": rain},
        {"dt": stamp(1, 13), "main": {"temp_max": 90, "temp_min": 20}, "weather": sun}]}}
    for feed, reply in replies.items():
        monkeypatch.setattr(feed, "get", lambda query, key, reply=reply: reply)
    assert weather.get_forecast(now.date() + timedelta(days=day)) == expected


def star(hr):
    row = next(line for line in CATALOG.read_text().splitlines() if line.startswith(f"{hr},"))
    return make_star(*map(float, row.split(",")[1:]))


def altitude_azimuth(star, latitude, longitude, when):
    """Degrees above the horizon, and clockwise from north."""
    latitude = math.radians(latitude)
    east, north, up = direction(star, sidereal_time(longitude, when), math.sin(latitude), math.cos(latitude))
    return math.degrees(math.asin(up)), math.degrees(math.atan2(east, north)) % 360


def test_stars_are_where_they_should_be():
    # The pole star stands due north, as high as the observer's latitude.
    altitude, azimuth = altitude_azimuth(star(424), *SAN_DIEGO, NIGHT)
    assert abs(altitude - SAN_DIEGO[0]) < 1 and min(azimuth, 360 - azimuth) < 1.5
    # Sirius passes due south, at 90 - latitude + declination, near midnight on New Year.
    track = [altitude_azimuth(star(2491), *SAN_DIEGO, NIGHT + timedelta(minutes=m)) for m in range(-240, 0)]
    highest = max(track)
    assert abs(highest[0] - (90 - 32.72 - 16.72)) < 0.1 and abs(highest[1] - 180) < 1
    assert 75 < 240 - track.index(highest) < 135  # crosses between 11:45pm and 12:45am


def test_sky_depends_on_the_place():
    here, there = (visible_stars(*place, NIGHT, 400, 224) for place in (SAN_DIEGO, SYDNEY))
    assert len(here) > 100 and len(there) > 100 and set(here) != set(there)
    assert all(0 <= x < 400 and 0 <= y < 224 for x, y, _ in here + there)


def test_east_is_left_when_facing_south():
    # Regulus is in the southeast at this hour and Sirius in the southwest
    assert altitude_azimuth(star(3982), *SAN_DIEGO, NIGHT)[1] < 180 < altitude_azimuth(star(2491), *SAN_DIEGO, NIGHT)[1]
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
@pytest.mark.parametrize("time_str", [None, "1:11am", "10:00pm", "20:00"])
def test_no_star_can_touch_the_text(monkeypatch, today, magnitude, time_str):
    """Fills the whole sky with stars, so this holds for any place and night."""
    def shot(now, stars):
        monkeypatch.setattr("lib.overnight.visible_stars", lambda *args: stars)
        draw = Draw()
        draw_overnight(draw, now, today, SAN_DIEGO, time_str)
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


@pytest.mark.parametrize("location", [SAN_DIEGO, SYDNEY, (None, None)])
@pytest.mark.parametrize("today", [TODAY, None])
@pytest.mark.parametrize("before, after", [("9:59pm", "10:00pm"), ("12:59am", "1:00am"), ("11:11pm", "11:12pm"), ("23:59", "0:00")])
def test_new_time_matches_a_full_redraw(before, after, today, location):
    def shot(time_str):
        draw = Draw()
        draw_overnight(draw, datetime(2026, 9, 23, 2), today, location, time_str)
        return draw
    old = shot(before)
    changed = old.get_image_obj().copy()
    draw_night_time(old, after)
    new = old.get_image_obj()
    assert ImageChops.difference(new, shot(after).get_image_obj()).getbbox() is None
    pairs = {(a, b) for a, b in zip(changed.tobytes(), new.tobytes()) if a != b}
    assert pairs and pairs <= {(0, 255), (255, 0)}  # all a partial update can show


def test_night_time_is_large_with_a_white_date_and_gray_sunrise():
    draw = Draw()
    draw_overnight(draw, datetime(2026, 9, 23, 22), TODAY, SAN_DIEGO, "10:47pm")
    left, top, right, bottom = draw.night_time_spot.box
    assert bottom - top > 1.4 * draw.DSfnt64.getbbox("0123456789:")[3] * 36 / 44
    beside_moon = draw.get_image_obj().crop((230, bottom + 8, 374, 224))
    date, sunrise = beside_moon.crop((0, 0, 144, 30)), beside_moon.crop((0, 40, 144, 70))
    assert date.getextrema()[1] == 0xFF and sum(v == 0xFF for v in date.tobytes()) > 200
    assert sum(v == 0xC0 for v in sunrise.tobytes()) > 200


def test_time_box_holds_every_time_and_misses_the_moon():
    draw = Draw()
    for location, forecast in ((SAN_DIEGO, TODAY), (SAN_DIEGO, None), ((None, None), None)):
        draw_overnight(draw, datetime(2026, 9, 23, 2), forecast, location, "1:11am")
        left, top, right, bottom = draw.night_time_spot.box
        assert right < 400 and left > (0 if None in location else 204)
        blank = draw.get_image_obj().copy()
        blank.paste(0, (left, top, right + 1, bottom + 1))
        for hour in range(24):
            for minute in (0, 11, 28, 44, 59):
                now = datetime(2026, 9, 23, hour, minute)
                for time_str in (now.strftime("%-I:%M%p").lower(), now.strftime("%-H:%M")):
                    draw_night_time(draw, time_str)
                    rest = draw.get_image_obj().copy()
                    rest.paste(0, (left, top, right + 1, bottom + 1))
                    assert rest.tobytes() == blank.tobytes()
