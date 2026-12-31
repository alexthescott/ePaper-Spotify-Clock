"""
Fits text into the clock's columns. Widths are summed letter by letter, on the
whole pixels these fonts are drawn on.
"""
import unicodedata
from functools import lru_cache
from typing import List, Tuple

from PIL import ImageFont

FONTS = {"DS": "ePaperFonts/Nintendo-DS-BIOS.ttf", "Habbo": "ePaperFonts/Habbo.ttf"}

MAX_LINE_WIDTH = 189
MAX_PIECE_WIDTH = 177  # of a split word, which leaves room for the hyphen


class RememberingFont(ImageFont.FreeTypeFont):
    """Keeps text it has drawn, since most of the screen stays the same between refreshes."""
    @lru_cache(maxsize=256)
    def getmask2(self, *args, **kwargs):
        return super().getmask2(*args, **kwargs)

    @lru_cache(maxsize=1024)
    def getlength(self, *args, **kwargs):
        return super().getlength(*args, **kwargs)


@lru_cache(maxsize=None)
def pixel_font(name: str, size: int) -> ImageFont.FreeTypeFont:
    """
    One of our fonts, which are only sharp at multiples of 16. Basic layout keeps
    letters on whole pixels: some Pillow builds default to Raqm, which doesn't.
    """
    return RememberingFont(FONTS[name], size, layout_engine=ImageFont.Layout.BASIC)


@lru_cache(maxsize=4096)
def _is_in_font(letter: str) -> bool:
    """Whether our main font has this character. It draws one it lacks the same way as U+FFFF, which no font has."""
    font = pixel_font("DS", 16)
    mask, missing = font.getmask(letter), font.getmask("\uffff")
    return mask.size != missing.size or bytes(mask) != bytes(missing)


def drawable(text: str) -> str:
    """
    Leaves out what our font can't draw, such as stacked accents and rare
    scripts, instead of showing black boxes. "?" stands in if nothing is left.
    """
    text = unicodedata.normalize("NFC", text)
    if all(map(_is_in_font, text)):
        return text
    kept = "".join(letter for letter in text if _is_in_font(letter))
    return " ".join(kept.split()) or "?"


@lru_cache(maxsize=4096)
def _letter_width(font: ImageFont.FreeTypeFont, letter: str) -> int:
    return round(font.getlength(letter))


def text_width(font: ImageFont.FreeTypeFont, text: str) -> int:
    return sum(_letter_width(font, letter) for letter in text)


def fits_on_a_line(font: ImageFont.FreeTypeFont, words: List[str]) -> bool:
    """Whether each of the words fits on a line of its own."""
    return all(text_width(font, word) < MAX_LINE_WIDTH for word in words)


def join_words(font: ImageFont.FreeTypeFont, words: List[str]) -> List[str]:
    """Puts as many words on each line as fit. A word that's too wide gets its own."""
    space = font.size // 8
    lines, width = [[]], 0
    for word in words:
        word_width = text_width(font, word)
        if width + word_width + space < MAX_LINE_WIDTH:
            lines[-1].append(word)
            width += word_width + space
        else:
            lines.append([word])
            width = word_width
    return [line for line in map(" ".join, lines) if line]


def split_word(font: ImageFont.FreeTypeFont, word: str) -> List[str]:
    """
    Splits a word that is too wide into pieces that fit. Pieces end in a hyphen,
    except where the break touches a Chinese, Japanese or Korean character:
    those scripts wrap without one.
    """
    pieces, piece, width = [], "", 0
    for letter in word:
        letter_width = _letter_width(font, letter)
        if piece and width + letter_width >= MAX_PIECE_WIDTH:
            pieces.append(piece + ("" if _is_cjk(piece[-1]) or _is_cjk(letter) else "-"))
            piece, width = "", 0
        piece += letter
        width += letter_width
    return pieces + [piece]


def wrap_text(font: ImageFont.FreeTypeFont, text: str) -> List[str]:
    """Wraps text into lines, splitting only the words that are too wide for one."""
    lines, pending = [], []
    for word in text.split(" "):
        if fits_on_a_line(font, [word]):
            pending.append(word)
            continue
        lines += join_words(font, pending)
        *full_lines, rest = split_word(font, word)
        lines += full_lines
        pending = [rest]  # the next words can share the last piece's line
    return lines + join_words(font, pending)


def truncate(font: ImageFont.FreeTypeFont, text: str, max_width: int) -> Tuple[str, bool]:
    """Cuts text to max_width and adds "...", and says whether that was needed."""
    width = 0
    for i, letter in enumerate(text):
        width += _letter_width(font, letter)
        if width >= max_width:
            return text[:i] + "...", True
    return text, False


def split_am_pm(time_str: str) -> Tuple[str, str]:
    """"4:20pm" is drawn in two sizes: "4:20" and "pm". 24-hour times have no second part."""
    return (time_str[:-2], time_str[-2:]) if time_str.endswith(("am", "pm")) else (time_str, "")


def _is_cjk(letter: str) -> bool:
    return "\u2e80" <= letter <= "\ud7ff" or "\uf900" <= letter <= "\ufaff" or "\uff00" <= letter <= "\uffef"
