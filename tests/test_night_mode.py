"""When the moon shows: at night, unless someone is listening. The real loop, on a pretend clock."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from lib.clock import Clock
from lib.schedule import NIGHT_END_HOUR, NIGHT_START_HOUR
from lib.weather import is_dark_out


class Stop(BaseException):
    pass


def at(clock_time, day=30):
    hour, minute = map(int, clock_time.split(":"))
    return datetime(2026, 12, day, hour, minute)


@pytest.fixture
def evening(monkeypatch):
    """
    Runs from start to end. music is [(from, to, uri)]. Returns every full-screen
    drawing as (time, "moon" or "music" or "idle"), plus the clock.
    """
    def run(start, end, music=(), prepare=lambda clock: None, draw_fails=lambda now: False):
        now = [start]
        clock = Clock()
        user = clock.users[0]
        clock.display.epd = MagicMock()
        user.login.sp, user.login.needs_reauth = MagicMock(), False
        shown = SimpleNamespace(screens=[], ticks=[], requests=0, forecasts=[], night_times=[], clock=clock)

        def ask(**kwargs):
            shown.requests += 1
            for begins, ends, uri in music:
                if begins <= now[0] < ends:
                    # a long album: the song on now ends when the music does
                    return {"is_playing": True, "progress_ms": 0, "item": {"uri": uri, "duration_ms": (ends - now[0]).total_seconds() * 1000}}
            return None

        def build_image(time_str):
            clock.logins.update()
            user._note_playing(ask())
            user.shows_listening = user.song_ends_at is not None
            screen[0] = "login" if user.login.needs_reauth else "music" if user.shows_listening else "idle"

        def draw_night(image, when, forecast, location, time_str):
            shown.night_times.append(time_str)
            screen[0] = "moon"

        def draw_to_epd():
            now[0] += timedelta(seconds=8)
            if draw_fails(now[0]):
                raise OSError("SPI")
            shown.screens.append((now[0], screen[0]))

        def pause(seconds):
            assert seconds >= 0
            now[0] += timedelta(seconds=seconds + 0.01)
            if now[0] >= end:
                raise Stop
            return False
        screen = [None]
        fake_dt = SimpleNamespace(now=lambda: now[0], combine=datetime.combine)
        monkeypatch.setattr("lib.clock.dt", fake_dt)
        monkeypatch.setattr("lib.clock.time", lambda: now[0].timestamp())
        monkeypatch.setattr("lib.clock.monotonic", lambda: now[0].timestamp())
        monkeypatch.setattr("lib.clock.sleep", pause)
        monkeypatch.setattr("lib.spotify_user.time.time", lambda: now[0].timestamp())
        monkeypatch.setattr("lib.logins.LoginServer", MagicMock())
        monkeypatch.setattr("lib.clock.draw_overnight", draw_night)
        monkeypatch.setattr(user.login, "keep_fresh", lambda: None)
        monkeypatch.setattr(user.login, "pick_up_new_login", lambda: None)
        user.login.sp.currently_playing.side_effect = ask
        for name, fake in (("pause", pause), ("build_image", build_image), ("push_time", lambda time_str: shown.ticks.append((now[0], time_str))),
                           ("set_weather", lambda: setattr(clock, "weather_info", (1, 2, 3))), ("set_sunset_info", lambda: None)):
            monkeypatch.setattr(clock, name, fake)
        monkeypatch.setattr(clock.display, "send", lambda image: draw_to_epd())
        monkeypatch.setattr(clock.weather, "get_forecast", shown.forecasts.append)
        prepare(clock)
        with pytest.raises(Stop):
            clock.tick_tock()
        return shown
    return run


def changes(shown):
    """The screens in order, without repeats: [("22:00", "moon"), ...]"""
    result = []
    for when, screen in shown.screens:
        if not result or result[-1][1] != screen:
            result.append((when, screen))
    return result


NIGHT_STARTS, NIGHT_ENDS = at(f"{NIGHT_START_HOUR}:00"), at(f"{NIGHT_END_HOUR:02}:00", 31)
MINUTE = timedelta(minutes=1)


def test_quiet_night(evening):
    shown = evening(NIGHT_STARTS - 10 * MINUTE, NIGHT_ENDS + 10 * MINUTE)
    (_, first), (moon_at, second), (day_at, third) = changes(shown)
    assert (first, second, third) == ("idle", "moon", "idle")
    assert NIGHT_STARTS <= moon_at <= NIGHT_STARTS + MINUTE and NIGHT_ENDS <= day_at <= NIGHT_ENDS + MINUTE
    moons = [when for when, screen in shown.screens if screen == "moon"]
    half_hours = (NIGHT_ENDS - NIGHT_STARTS) // (30 * MINUTE)
    assert half_hours - 1 <= len(moons) <= half_hours + 2  # a full refresh every half hour
    assert any(at("00:00", 31) <= when <= at("00:01", 31) for when in moons)  # and for the new date
    assert set(shown.forecasts) == {date(2026, 12, 31)}  # tomorrow's before midnight, today's after


def test_time_is_right_all_night(evening):
    shown = evening(NIGHT_STARTS, NIGHT_ENDS - MINUTE)
    for when, time_str in shown.ticks:
        assert when.strftime("%-I:%M%p").lower() == time_str and when.second <= 15
    assert len(shown.ticks) + len(shown.night_times) >= (NIGHT_ENDS - NIGHT_STARTS) // MINUTE - 11


def test_v1_displays_leave_the_time_out(evening, monkeypatch):
    shown = evening(at("22:10"), at("05:00", 31), prepare=lambda clock: monkeypatch.setattr(clock.ds, "partial_update", False))
    assert shown.night_times == [None, None] and not shown.ticks  # drawn once at the start and at midnight


def test_failed_time_update_leads_to_a_full_redraw(evening):
    def failing(clock):
        def push_time(time_str):
            raise OSError("SPI")
        clock.push_time = push_time
    shown = evening(at("22:10"), at("22:20"), prepare=failing)
    assert 3 <= len(shown.screens) <= 12


def test_music_interrupts_the_night_then_the_moon_returns(evening):
    shown = evening(at("22:30"), at("23:59"), [(at("22:50"), at("23:10"), "song")])
    (_, first), (music_at, second), *rest, (moon_at, last) = changes(shown)
    assert (first, second, last) == ("moon", "music", "moon")
    assert at("22:50") <= music_at <= at("22:52")
    assert at("23:24") <= moon_at <= at("23:26")  # 15 minutes after the music stopped
    assert [screen for _, screen in rest] == ["idle"]


def test_music_in_the_small_hours_counts_too(evening):
    shown = evening(at("02:30", 31), at("04:30", 31), [(at("03:00", 31), at("03:20", 31), "song")])
    assert [screen for _, screen in changes(shown)] == ["moon", "music", "idle", "moon"]
    assert len(shown.ticks) >= 15  # and the time keeps changing meanwhile


def test_moon_waits_for_the_music_to_finish(evening):
    shown = evening(at("20:30"), at("23:59"), [(at("20:30"), at("22:40"), "album")])
    moon_at = next(when for when, screen in shown.screens if screen == "moon")
    assert at("22:54") <= moon_at <= at("22:56")


def test_music_just_before_night_still_gets_its_grace(evening):
    stops = NIGHT_STARTS - 5 * MINUTE
    shown = evening(stops - 25 * MINUTE, NIGHT_STARTS + 60 * MINUTE, [(stops - 25 * MINUTE, stops, "album")])
    moon_at = next(when for when, screen in shown.screens if screen == "moon")
    assert stops + 14 * MINUTE <= moon_at <= stops + 16 * MINUTE


def test_short_breaks_do_not_bring_the_moon_back(evening):
    shown = evening(at("22:00"), at("23:30"), [(at("22:05") + timedelta(minutes=12 * i), at("22:08") + timedelta(minutes=12 * i), "song") for i in range(8)])
    after_music = shown.screens[[screen for _, screen in shown.screens].index("music"):]
    assert "moon" not in [screen for _, screen in after_music]


def test_the_same_song_again_interrupts_the_moon(evening):
    shown = evening(at("20:58"), at("23:30"), [(at("20:58"), at("21:01"), "song"), (at("22:40"), at("22:50"), "song")])
    assert [screen for _, screen in changes(shown)] == ["music", "idle", "moon", "music", "idle", "moon"]


def test_restarting_at_night_while_listening_skips_the_moon(evening):
    shown = evening(at("23:00"), at("23:10"), [(at("22:00"), at("23:59"), "album")])
    assert {screen for _, screen in shown.screens} == {"music"}


def test_a_quiet_night_asks_spotify_about_once_a_minute(evening):
    shown = evening(at("22:00"), at("23:59"))
    assert 100 <= shown.requests <= 125


def test_display_trouble_is_retried_calmly(evening):
    tries = []
    shown = evening(at("22:10"), at("23:00"), draw_fails=lambda now: now < at("22:30") and not tries.append(now))
    assert len(tries) <= 5  # every five minutes, not constantly
    assert changes(shown)[0][1] == "moon"


def test_login_code_stays_up_until_two(evening):
    shown = evening(at("23:30"), at("02:30", 31), prepare=lambda clock: setattr(clock.users[0].login, "needs_reauth", True))
    (_, first), (moon_at, second) = changes(shown)
    assert (first, second) == ("login", "moon") and at("02:00", 31) <= moon_at <= at("02:04", 31)


def test_dark_mode_lasts_until_six(monkeypatch):
    for hour, dark in ((21, True), (23, True), (3, True), (5, True), (6, False), (12, False)):
        monkeypatch.setattr("lib.weather.datetime", SimpleNamespace(now=lambda: datetime(2026, 12, 31, hour, 30)))
        assert is_dark_out((17, 0)) is dark
