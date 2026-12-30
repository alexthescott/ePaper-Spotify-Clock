import unicodedata

import pytest
from PIL import Image, ImageFont

from lib.draw import Draw

FONT = "ePaperFonts/Nintendo-DS-BIOS.ttf"
COLUMN_WIDTH = 194


@pytest.fixture
def draw():
    return Draw(local_run=True)


@pytest.mark.parametrize("size", [0, 1])
@pytest.mark.parametrize("text", [
    "Supercalifragilisticexpialidocious (Remastered Version)",
    "Don't Stop Me Now",
    "A" * 60 + " and B",
    "Dvořák: Symphony No. 9 Zażółć gęślą jaźń",
    "Группа крови на рукаве мой порядковый номер",
    "夜に駆ける夜に駆ける夜に駆ける夜に駆ける",
    "작은 것들을 위한 시",
])
def test_wrapped_lines_fit_and_keep_the_text(draw, text, size):
    lines = draw.wrap_text(text, size)
    assert all(draw.get_text_width(line, size) <= COLUMN_WIDTH for line in lines)
    assert "".join(lines).replace("-", "").replace(" ", "") == text.replace("-", "").replace(" ", "")


def test_japanese_wraps_without_hyphens(draw):
    lines = draw.wrap_text("夜に駆ける" * 4, 1)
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
    composed, decomposed = Draw(True), Draw(True)
    composed.draw_track_text("Dvořák", 5, 26)
    decomposed.draw_track_text(unicodedata.normalize("NFD", "Dvořák"), 5, 26)
    assert composed.image_obj.tobytes() == decomposed.image_obj.tobytes()


def save_art(shade):
    Image.new("L", (199, 199), shade).save("cache/album_art/AlbumImage_resize.PNG")
    Image.new("L", (46, 46), shade).save("cache/album_art/AlbumImage_thumbnail.PNG")


def test_art_fetched_in_weather_mode_is_not_stale_afterwards():
    save_art(255)
    Draw(True).draw_album_image(False)

    save_art(0)
    draw = Draw(True)
    draw.set_weather_mode(True)
    draw.draw_album_image(False)
    draw.set_weather_mode(False)
    draw.draw_album_image(False, convert_image=False)
    assert draw.image_obj.convert("L").getpixel((50, 50)) == 0


@pytest.mark.parametrize("mode", ["L", "1"])
def test_dark_mode_inverts(draw, mode):
    draw.image_mode = mode
    draw.clear_image()
    draw.image_draw.point((0, 0), fill=0)
    draw.dark_mode_flip()
    assert draw.image_obj.getpixel((0, 0)) == 255
    assert draw.image_obj.getpixel((1, 0)) == 0
