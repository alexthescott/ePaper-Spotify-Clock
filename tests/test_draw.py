import io
import unicodedata
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from PIL import Image, ImageFont, ImageOps

from lib.album_art import AlbumArt
from lib.draw import MUSIC_ICONS, Draw
from lib.text_layout import drawable, pixel_font, text_width, wrap_text

FONT = "ePaperFonts/Nintendo-DS-BIOS.ttf"
COLUMN_WIDTH = 194


@pytest.fixture
def draw():
    return Draw()


@pytest.mark.parametrize("size", [16, 32])
@pytest.mark.parametrize("text", [
    "Supercalifragilisticexpialidocious (Remastered Version)",
    "Don't Stop Me Now",
    "A" * 60 + " and B",
    "Dvořák: Symphony No. 9 Zażółć gęślą jaźń",
    "Группа крови на рукаве мой порядковый номер",
    "夜に駆ける夜に駆ける夜に駆ける夜に駆ける",
    "작은 것들을 위한 시",
])
def test_wrapped_lines_fit_and_keep_the_text(text, size):
    font = pixel_font("DS", size)
    lines = wrap_text(font, text)
    assert all(text_width(font, line) <= COLUMN_WIDTH for line in lines)
    assert "".join(lines).replace("-", "").replace(" ", "") == text.replace("-", "").replace(" ", "")


def test_japanese_wraps_without_hyphens():
    lines = wrap_text(pixel_font("DS", 32), "夜に駆ける" * 4)
    assert len(lines) > 1
    assert not any("-" in line for line in lines)


def test_font_covers_common_scripts():
    font = ImageFont.truetype(FONT, 16)
    missing = bytes(font.getmask("\U000F0000"))
    for char in "ãåøłřşőơếКиноЖжレモン米津방탄":
        assert bytes(font.getmask(char)) != missing, char


def test_new_letters_match_the_original_size():
    font = ImageFont.truetype(FONT, 32)
    for new, original in ("ÃA", "ŘR", "ãa", "řr", "ēe", "ńn"):
        assert font.getlength(new) == font.getlength(original)
    for new, original in ("НH", "жx"):
        assert font.getbbox(new)[1::2] == font.getbbox(original)[1::2]


def test_letters_stay_on_whole_pixels(draw):
    for font in (draw.DSfnt16, draw.DSfnt32, draw.DSfnt64, draw.helveti32):
        assert font.getlength("Blinding Lights").is_integer()


def test_separate_accents_are_combined(draw):
    composed, decomposed = Draw(), Draw()
    composed.draw_song("Dvořák", "Dvořák", 5, 26, 190)
    decomposed.draw_song(*[unicodedata.normalize("NFD", "Dvořák")] * 2, 5, 26, 190)
    assert composed.image_obj.tobytes() == decomposed.image_obj.tobytes()


def test_a_cover_is_ready_in_both_sizes_and_only_the_display_s_shades(monkeypatch):
    fade = io.BytesIO()
    Image.linear_gradient("L").resize((640, 640)).convert("RGB").save(fade, "JPEG")
    links = []
    monkeypatch.setattr(requests, "get", lambda link, timeout: links.append(link) or MagicMock(content=fade.getvalue()))
    art = AlbumArt(four_grays=True)
    cover = art.show("https://i/1")
    assert (cover.full.size, cover.thumbnail.size) == ((199, 199), (46, 46))
    for image in (cover.full, cover.thumbnail):
        assert set(image.tobytes()) == {0x00, 0x80, 0xC0, 0xFF}
    assert art.show("https://i/1") is cover and links == ["https://i/1"]


@pytest.mark.parametrize("reply", [requests.exceptions.ConnectionError(), MagicMock(content=b"not an image")])
def test_a_failed_download_shows_na_and_is_tried_again(monkeypatch, reply):
    tries = []

    def get(link, timeout):
        tries.append(link)
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(requests, "get", get)
    art = AlbumArt(four_grays=True)
    assert art.show("https://i/1") is art.show("https://i/1") is art.not_available()
    assert len(tries) == 2


@pytest.mark.parametrize("mode", ["L", "1"])
def test_dark_mode_inverts(draw, mode):
    draw.image_mode = mode
    draw.clear_image()
    draw.image_draw.point((0, 0), fill=0)
    draw.dark_mode_flip()
    assert draw.image_obj.getpixel((0, 0)) == 255
    assert draw.image_obj.getpixel((1, 0)) == 0


@pytest.mark.parametrize("text, drawn", [
    ("Dvořák 夜に駆ける 작은 (Live)  x2", "Dvořák 夜に駆ける 작은 (Live)  x2"),  # untouched, spaces too
    ("Dvor\u030ca\u0301k", "Dvořák"),  # accents sent separately
    ("(\u0338\u0322\u031b)v\u0334\u0322 \u0fc3\u0942 OOoo\u263c\u20dd", "()v OOoo\u263c"),  # a real title has 200 more like these
    ("\u0fc3\u0942", "?"),
    ("", ""),
])
def test_characters_the_font_lacks_are_left_out(text, drawn):
    assert drawable(text) == drawn


def test_every_name_on_the_screen_is_drawable(draw):
    def screen(name):
        draw.clear_image()
        draw.draw_song(name, name, 5, 26, 190)
        draw.draw_spot_context("playlist", name, 25, 204)
        draw.detailed_weather_album_name(name)
        return draw.get_image_obj().tobytes()
    assert screen("So\u0338ng\ua411") == screen("Song")


@pytest.mark.parametrize("name", MUSIC_ICONS)
def test_music_icons_share_one_size_and_position(name):
    """They're all pasted by the top left corner, so the margins have to match too."""
    icon = Image.open(f"Icons/music_context/{name}.png").convert("L")
    assert icon.size == (22, 22)
    assert ImageOps.invert(icon).getbbox() == (3, 3, 19, 19)


@pytest.mark.parametrize("on_right", [True, False])
@pytest.mark.parametrize("days_left", [None, 14, 9, 0])
@pytest.mark.parametrize("temperatures", [None, (64, 71, 55), (104, 108, -10), (-10, -8, -15)])
@pytest.mark.parametrize("before, after, is_24_hour", [("9:59pm", "10:00pm", False), ("2:15pm", "2:16pm", False), ("9:59", "10:00", True), ("19:59", "20:00", True)])
def test_nothing_in_the_bar_touches(draw, monkeypatch, on_right, days_left, temperatures, before, after, is_24_hour):
    """Even once the time has grown, and with a login warning in the date's place."""
    draw.ds = SimpleNamespace(**{**vars(draw.ds), "time_on_right": on_right, "twenty_four_hour_clock": is_24_hour})
    monkeypatch.setattr("lib.draw.dt", SimpleNamespace(now=lambda: datetime(2026, 11, 30)))  # as wide as dates get
    spots = []
    text = draw.image_draw.text
    draw.image_draw.text = lambda position, *args, **kwargs: (spots.append((position, args[0], kwargs["font"])), text(position, *args, **kwargs))
    draw.draw_date_time_temp(temperatures, before, days_left)
    middle = [(x, x + font.getlength(words)) for (x, _), words, font in spots if words in ("Mon", "Nov 30") or "REAUTH" in words]
    assert len(middle) == (2 if days_left is None else 3)
    left, right = draw._bar_middle(draw._temperatures_width(temperatures), max(map(draw._time_width, (before, after))))
    assert all(left + 8 <= start and end <= right - 8 for start, end in middle)


def test_temperature_is_centered_beside_the_high_and_low(draw):
    draw._draw_temperatures(10, (88, 88, 88))
    ink = ImageOps.invert(draw.get_image_obj().convert("L"))
    now_end = 10 + int(draw.image_draw.textlength("88", font=draw.DSfnt64))
    _, now_top, _, now_bottom = ink.crop((0, 0, now_end, 300)).getbbox()
    _, high_top, _, low_bottom = ink.crop((now_end + 20, 0, 400, 300)).getbbox()
    assert now_top - high_top == low_bottom - now_bottom > 0
