"""Chooses how large to write a song's title and artists, so they fill their column without touching."""
from typing import Callable, List, NamedTuple

from PIL import ImageFont

from lib.text_layout import MAX_LINE_WIDTH, drawable, fits_on_a_line, join_words, pixel_font, text_width, wrap_text

LARGE, MEDIUM, SMALL = 64, 32, 16
LINE_SPACING = {LARGE: 43, MEDIUM: 26, SMALL: 12}

# From best to worst. Two medium texts are easier to read than a large one above a small one.
SIZES = ((LARGE, LARGE), (LARGE, MEDIUM), (MEDIUM, LARGE), (MEDIUM, MEDIUM),
         (LARGE, SMALL), (MEDIUM, SMALL), (SMALL, MEDIUM), (SMALL, SMALL))

SPACE_ABOVE_TITLE = {LARGE: 0, MEDIUM: 6, SMALL: 5}  # so that it isn't crowded by the name; large letters have their own

MIN_GAP = 4  # empty pixels between the title and the artists
MAX_TITLE_LINES_WHEN_CUT = 8


class Block(NamedTuple):
    """Lines of text and where they go."""
    lines: List[str]
    size: int
    y: int

    def font(self) -> ImageFont.FreeTypeFont:
        return pixel_font("DS", self.size)

    def line_y(self, i: int) -> int:
        return self.y + i * LINE_SPACING[self.size]

    def ink_top(self) -> int:
        return min(self.line_y(i) + self.font().getbbox(line)[1] for i, line in enumerate(self.lines))

    def ink_bottom(self) -> int:
        return max(self.line_y(i) + self.font().getbbox(line)[3] for i, line in enumerate(self.lines))


class SongLayout(NamedTuple):
    title: Block
    artists: Block

    def is_clear(self) -> bool:
        return self.artists.ink_top() - self.title.ink_bottom() >= MIN_GAP


def lay_out_song(title: str, artists: str, top: int, bottom: int) -> SongLayout:
    """The title from top down and the artists from bottom up, as large as they fit together."""
    title, artists = drawable(title), drawable(artists)
    for title_size, artists_size in SIZES:
        if _suits_title(title, title_size) and _suits_artists(artists, artists_size):
            layout = SongLayout(_from_top(_wrap(title, title_size), title_size, top),
                                _from_bottom(_wrap(artists, artists_size), artists_size, bottom))
            if layout.is_clear():
                return layout
    return _cut_to_fit(title, artists, top, bottom)


def _wrap(text: str, size: int) -> List[str]:
    font = pixel_font("DS", size)
    return (join_words(font, text.split(" ")) if size == LARGE else wrap_text(font, text)) or [""]


def _suits_title(title: str, size: int) -> bool:
    if size == LARGE:
        lines = _wrap(title, LARGE)
        return len(lines) <= 2 and fits_on_a_line(pixel_font("DS", LARGE), lines)
    return size == SMALL or _total_width(title, MEDIUM) <= 5 * MAX_LINE_WIDTH


def _suits_artists(artists: str, size: int) -> bool:
    if size == LARGE:
        words = artists.split(" ")
        return len(words) <= 2 and fits_on_a_line(pixel_font("DS", LARGE), words)
    return size == SMALL or _total_width(artists, MEDIUM) <= 4 * MAX_LINE_WIDTH


def _total_width(text: str, size: int) -> int:
    return sum(text_width(pixel_font("DS", size), line) for line in _wrap(text, size))


def _from_top(lines: List[str], size: int, top: int) -> Block:
    return Block(lines, size, top + SPACE_ABOVE_TITLE[size])


def _from_bottom(lines: List[str], size: int, bottom: int) -> Block:
    return Block(lines, size, bottom - (LINE_SPACING[size] - (size != SMALL)) * len(lines))


def _cut_to_fit(title: str, artists: str, top: int, bottom: int) -> SongLayout:
    """For the few songs too long even in small text: ends the title, then the artists, in "..."."""
    title_block = _from_top(_cut(_wrap(title, SMALL), MAX_TITLE_LINES_WHEN_CUT), SMALL, top)
    lines = _wrap(artists, SMALL)
    return _largest_clear(lambda count: SongLayout(title_block, _from_bottom(_cut(lines, count), SMALL, bottom)), len(lines))


def _largest_clear(make: Callable[[int], SongLayout], most: int) -> SongLayout:
    return next((layout for layout in map(make, range(most, 1, -1)) if layout.is_clear()), make(1))


def _cut(lines: List[str], most: int) -> List[str]:
    if len(lines) <= most:
        return lines
    last = lines[most - 1]
    while text_width(pixel_font("DS", SMALL), last + "...") >= MAX_LINE_WIDTH:
        last = last[:-1]
    return lines[:most - 1] + [last.rstrip(" -,") + "..."]
