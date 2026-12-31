"""
The cover on the clock's screen, in the shades the display has. It's kept in
memory, so a song that's still playing costs nothing to draw again.
"""
import io
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional

import requests
from PIL import Image

from lib.clock_logging import logger

COVER_SIZE = 199
THUMBNAIL_SIZE = 46  # beside the detailed weather

NOT_AVAILABLE = Path("Icons/album_na/NA.png")
FOUR_GRAYS = (0xFF, 0xC0, 0x80, 0x00)


@lru_cache(maxsize=1)
def _four_gray_palette() -> Image.Image:
    palette = Image.new("P", (1, 1))
    palette.putpalette([channel for gray in FOUR_GRAYS for channel in (gray, gray, gray)] + [0] * (768 - 12))
    return palette


def to_four_grays(image: Image.Image) -> Image.Image:
    """Floyd-Steinberg dithering to the only four shades the display has."""
    return image.convert("RGB").quantize(palette=_four_gray_palette(), dither=Image.Dither.FLOYDSTEINBERG).convert("L")


@dataclass
class Cover:
    """One cover in both of the sizes the clock shows."""
    full: Image.Image
    thumbnail: Image.Image


class AlbumArt:
    def __init__(self, four_grays: bool):
        self.four_grays = four_grays
        self.link: Optional[str] = None
        self.cover: Optional[Cover] = None
        self._not_available: Optional[Cover] = None

    def show(self, link: Optional[str]) -> Cover:
        """The cover at link, or the "no album art" image if there's none to be had."""
        if link and link != self.link:
            self._download(link)
        if link and link == self.link:
            return self.cover
        logger.warning("No album art found, drawing NA.png")
        return self.not_available()

    def not_available(self) -> Cover:
        if not self._not_available:
            self._not_available = self._prepare(NOT_AVAILABLE.read_bytes())
        return self._not_available

    def _download(self, link: str) -> None:
        try:
            response = requests.get(link, timeout=25)
            response.raise_for_status()
            self.cover = self._prepare(response.content)
            self.link = link
        except (requests.exceptions.RequestException, OSError) as e:
            logger.error("Failed to get %s: %s", link, e)

    def _prepare(self, file: bytes) -> Cover:
        return Cover(self._shrink(file, COVER_SIZE), self._shrink(file, THUMBNAIL_SIZE))

    def _shrink(self, file: bytes, size: int) -> Image.Image:
        image = Image.open(io.BytesIO(file))
        image.thumbnail((size, size))  # on a file just opened, this only reads the detail it needs
        image = image.convert("L")
        return to_four_grays(image) if self.four_grays else image
