"""Ticking the time over on a four-gray image, between full refreshes."""
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image, ImageChops

from lib.clock import Clock
from lib.display_settings import DisplaySettings
from lib.draw import Draw
from lib.panel import to_plane, wake_update_sleep


@pytest.fixture
def panel(monkeypatch):
    """A fake display that remembers what was written to each of its memories."""
    epd = MagicMock(memory={}, code=None)
    epd.send_command.side_effect = lambda code: setattr(epd, "code", code)
    epd.send_data2.side_effect = lambda data: epd.memory.update({epd.code: data})
    config = SimpleNamespace(module_init=MagicMock(return_value=0))
    monkeypatch.setitem(sys.modules, "waveshare_epd", SimpleNamespace(epdconfig=config))
    return epd


def finished_image(time_str, dark, on_right=True):
    draw = Draw()
    draw.ds = SimpleNamespace(**{**vars(draw.ds), "time_on_right": on_right})
    for i, gray in enumerate((0xC0, 0x80, 0x00)):
        draw.image_draw.rectangle((i * 130, 20, i * 130 + 100, 200), fill=gray)
    draw.draw_date_time_temp((70, 75, 60), time_str)
    draw.draw_border_lines()
    if dark:
        draw.dark_mode_flip()
    return draw


@pytest.mark.parametrize("on_right", [True, False])
@pytest.mark.parametrize("dark", [False, True])
@pytest.mark.parametrize("before, after", [("4:20pm", "4:21pm"), ("9:59am", "10:00am"), ("12:59pm", "1:00pm"), ("9:59", "10:00")])
def test_new_time_matches_a_full_redraw(before, after, dark, on_right):
    ticked, redrawn = finished_image(before, dark, on_right), finished_image(after, dark, on_right)
    original = ticked.get_image_obj().copy()
    ticked.replace_time(after, dark)

    # The date is centered between its neighbours, so it shifts when the time's
    # width changes, but only on the next full refresh. Compare the time alone.
    box = (247, 228, 400, 300) if on_right else (0, 228, 158, 300)
    assert ImageChops.difference(ticked.get_image_obj().crop(box), redrawn.get_image_obj().crop(box)).getbbox() is None

    changed = ImageChops.difference(ticked.get_image_obj(), original).getbbox()
    assert changed[0] >= box[0] and changed[1] >= box[1] and changed[2] <= box[2]
    assert set(ticked.get_image_obj().crop(changed).tobytes()) <= {0, 255}


def test_grays_are_never_driven(panel, monkeypatch):
    clock = Clock()
    clock.display.epd, clock.flip_to_dark = panel, False
    clock.image_obj = finished_image("4:20pm", dark=False)
    before = clock.image_obj.get_image_obj().copy()
    clock.push_time("4:21pm")

    old, new = panel.memory[0x26], panel.memory[0x24]
    assert old == to_plane(before) and new == to_plane(clock.image_obj.get_image_obj())
    driven = [(i % 50 * 8, i // 50) for i in range(len(old)) if old[i] != new[i]]
    assert driven and all(x >= 240 and y >= 228 for x, y in driven)
    panel.TurnOnDisplay_Partial.assert_called_once()
    panel.sleep.assert_called_once()


def test_panel_sleeps_even_if_the_update_fails(panel):
    panel.TurnOnDisplay_Partial.side_effect = OSError("SPI")
    with pytest.raises(OSError):
        wake_update_sleep(panel, Image.new("L", (400, 300)), Image.new("L", (400, 300)))
    panel.sleep.assert_called_once()


def main_settings(**changes):
    return {"sunset_flip": True, "always_dark_mode": False, "twenty_four_hour_clock": False,
            "time_on_right": True, "sleep_epd": True, "four_gray_scale": True, "use_epd_libV2": True, **changes}


@pytest.mark.parametrize("v2", [True, False])
def test_partial_updates_follow_the_panel_not_a_setting(v2):
    settings = DisplaySettings.__new__(DisplaySettings)
    # older config files still have the setting, which is ignored
    settings.load_main_settings(main_settings(use_epd_libV2=v2, partial_update=not v2))
    assert settings.partial_update is v2


@pytest.mark.parametrize("dark", [False, True])
def test_loop_ticks_each_minute_between_full_refreshes(panel, monkeypatch, dark):
    class Stop(BaseException):
        pass
    now = [datetime(2026, 12, 30, 16, 20, 10)]
    monkeypatch.setattr("lib.clock.dt", SimpleNamespace(now=lambda: now[0]))
    monkeypatch.setattr("lib.clock.time", lambda: now[0].timestamp())
    monkeypatch.setattr("lib.clock.monotonic", lambda: now[0].timestamp())
    monkeypatch.setattr("lib.song_watch.time.time", lambda: now[0].timestamp())
    clock = Clock()
    clock.display.epd = panel
    events = []

    def pause(seconds):
        now[0] += timedelta(seconds=max(seconds, 0))
        if sum(e[0] == "full" for e in events) == 2:
            raise Stop
        return False

    def build(time_str):
        clock.flip_to_dark = dark
        clock.image_obj = finished_image(time_str, dark)
    monkeypatch.setattr(clock, "pause", pause)
    monkeypatch.setattr(clock, "build_image", build)
    monkeypatch.setattr(clock, "set_weather", lambda: None)
    monkeypatch.setattr(clock, "set_sunset_info", lambda: None)
    push = clock.push_time
    monkeypatch.setattr(clock, "push_time", lambda t: (events.append(("tick", t)), push(t)))
    monkeypatch.setattr(clock.display, "send", lambda image: events.append(("full", clock.image_obj.time_str)))
    with pytest.raises(Stop):
        clock.tick_tock()
    assert events == [("full", "4:20pm"), ("tick", "4:21pm"), ("tick", "4:22pm"), ("full", "4:23pm")]
    assert panel.Init_4Gray.call_count == 2  # a tick drops the gray waveform, so each full refresh needs a new init
