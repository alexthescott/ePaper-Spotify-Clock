"""
Changes part of a four-gray image on the 4.2" V2 panel without redrawing it.

Waveshare's driver offers four grays or partial updates, not both. But a
partial update only drives pixels that differ between the controller's "old"
memory (0x26) and "new" memory (0x24), so writing the same data to both
everywhere else leaves the grays there alone. Changed pixels must be black or
white. tools/partial_update_test.py checks this on a real display.
"""
from typing import Any, List

from PIL import Image


def to_plane(image: Image.Image) -> List[int]:
    """One bit per pixel, 1 = white, as the controller's memory wants it."""
    return list(image.convert("L").point(lambda v: 255 if v >= 128 else 0).convert("1", dither=Image.Dither.NONE).tobytes())


def _command(epd: Any, code: int, *data: int) -> None:
    epd.send_command(code)
    for byte in data:
        epd.send_data(byte)


def _write_plane(epd: Any, code: int, plane: List[int]) -> None:
    _command(epd, 0x4E, 0x00)  # start at the top left
    _command(epd, 0x4F, 0x00, 0x00)
    epd.send_command(code)
    epd.send_data2(plane)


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
    _write_plane(epd, 0x26, to_plane(old))
    _write_plane(epd, 0x24, to_plane(new))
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
