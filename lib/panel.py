"""
Talks to the 4.2" V2 panel directly, for what Waveshare's driver does slowly or
not at all.

Slowly: it turns a four-gray image into the controller's format one pixel at a
time in Python, which takes most of a second on a Pi Zero. show_four_grays sends
the same bytes, made by Pillow in a few milliseconds.

Not at all: changing part of a four-gray image without redrawing it. The driver
offers four grays or partial updates, not both. But a partial update only drives
pixels that differ between the controller's "old" memory (0x26) and "new" memory
(0x24), so writing the same data to both everywhere else leaves the grays there
alone. Changed pixels must be black or white. tools/partial_update_test.py checks
this on a real display.
"""
from typing import Any, Tuple

from PIL import Image


def _level(shade: int) -> int:
    """
    A shade as the driver reads it: 3 white, 2 dark gray, 1 light gray, 0 black.
    It renames the two exact grays first, then goes by the top two bits.
    """
    return {0xC0: 0x80, 0x80: 0x40}.get(shade, shade) >> 6


# A four-gray image is one bit per pixel in each of the controller's memories
FIRST_BIT = [255 if _level(shade) in (3, 1) else 0 for shade in range(256)]
SECOND_BIT = [255 if _level(shade) in (3, 2) else 0 for shade in range(256)]


def to_plane(image: Image.Image) -> bytes:
    """One bit per pixel, 1 = white, as the controller's memory wants it."""
    return image.convert("L").convert("1", dither=Image.Dither.NONE).tobytes()


def to_four_gray_planes(image: Image.Image) -> Tuple[bytes, bytes]:
    """What the controller's memories 0x24 and 0x26 should hold to show this image."""
    image = image.convert("L")
    return image.point(FIRST_BIT, "1").tobytes(), image.point(SECOND_BIT, "1").tobytes()


def show_four_grays(epd: Any, image: Image.Image) -> None:
    """A full refresh. Call the driver's Init_4Gray first."""
    first, second = to_four_gray_planes(image)
    _write_memory(epd, 0x24, first)
    _write_memory(epd, 0x26, second)
    epd.TurnOnDisplay_4GRAY()


def _command(epd: Any, code: int, *data: int) -> None:
    epd.send_command(code)
    for byte in data:
        epd.send_data(byte)


def _write_memory(epd: Any, code: int, plane: bytes) -> None:
    epd.send_command(code)
    epd.send_data2(plane)


def _go_to_top_left(epd: Any) -> None:
    _command(epd, 0x4E, 0x00)
    _command(epd, 0x4F, 0x00, 0x00)


def leave_gray_mode(epd: Any) -> None:
    """Resets the controller, dropping the four-gray waveform. The picture stays."""
    epd.reset()
    epd.ReadBusy()
    _command(epd, 0x12)
    epd.ReadBusy()
    _command(epd, 0x21, 0x00, 0x00)  # use both memories as they are
    _command(epd, 0x3C, 0x80)  # leave the border alone
    _command(epd, 0x11, 0x03)
    _command(epd, 0x44, 0x00, 0x31)
    _command(epd, 0x45, 0x00, 0x00, 0x2B, 0x01)


def partial_update(epd: Any, old: Image.Image, new: Image.Image) -> None:
    """Drives only the pixels that differ. Call leave_gray_mode first."""
    for code, image in ((0x26, old), (0x24, new)):
        _go_to_top_left(epd)
        _write_memory(epd, code, to_plane(image))
    epd.TurnOnDisplay_Partial()


def wake_update_sleep(epd: Any, old: Image.Image, new: Image.Image) -> None:
    """One update on a sleeping panel, which is put back to sleep even if it fails."""
    from waveshare_epd import epdconfig  # type: ignore # only on the Pi
    if epdconfig.module_init() != 0:
        raise OSError("display did not start")
    try:
        leave_gray_mode(epd)
        partial_update(epd, old, new)
    finally:
        epd.sleep()
