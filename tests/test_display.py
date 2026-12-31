"""Starting, drawing on and putting away the display."""
from unittest.mock import MagicMock

import pytest
from PIL import Image

from lib.display import STAND_IN_FILE, Display

IMAGE = Image.new("L", (400, 300), 0xC0)


@pytest.fixture
def display():
    display = Display()
    display.epd = MagicMock()
    return display


def test_a_full_refresh_starts_draws_and_sleeps(display):
    for refreshes in (1, 2):
        display.show(IMAGE)
        assert display.epd.Init_4Gray.call_count == display.epd.TurnOnDisplay_4GRAY.call_count == display.epd.sleep.call_count == refreshes


def test_a_display_that_does_not_start_is_released_and_started_again_next_time(display):
    display.epd.Init_4Gray.side_effect = [OSError("SPI"), None]
    with pytest.raises(OSError, match="SPI"):
        display.show(IMAGE)
    display.epd.epdconfig.module_exit.assert_called_once()
    display.epd.TurnOnDisplay_4GRAY.assert_not_called()
    display.show(IMAGE)
    display.epd.TurnOnDisplay_4GRAY.assert_called_once()


def test_it_sleeps_even_if_drawing_fails(display):
    display.epd.TurnOnDisplay_4GRAY.side_effect = OSError("SPI")
    with pytest.raises(OSError):
        display.show(IMAGE)
    display.epd.sleep.assert_called_once()


def test_without_a_display_the_picture_is_saved():
    display = Display()
    display.disconnect()
    display.show(IMAGE)
    assert Image.open(STAND_IN_FILE).tobytes() == IMAGE.tobytes()
