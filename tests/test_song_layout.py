"""A song's title and artists never touch, or leave their column, however long they are."""
import itertools

import pytest

from lib.song_layout import LARGE, MEDIUM, MIN_GAP, lay_out_song

TOP, COLUMN_WIDTH = 26, 194

TITLES = ["Go", "No Reason", "Into the Wave", "No Other Feeling", "Dvořák: Symphony No. 9 in E Minor, Op. 95",
          "Supercalifragilisticexpialidocious", "夜に駆ける " * 6, "A Very Long Title That Goes On (Remastered Live Version) " * 6, ""]
ARTISTS = ["Tōth", "Lady Gaga", "Adam Ratner, Jacob Mann, Sam Wilkes, Tamir Barzilay", "Wicca Phase Springs Eternal, Clams Casino, fish narc",
           "The Silhouettes Project, Pedro Retro, Meron T, Asher Kosher, Paya", "Someone With A Name, " * 30, "米津玄師", ""]


@pytest.mark.parametrize("bottom", [190, 210])
@pytest.mark.parametrize("title, artists", itertools.product(TITLES, ARTISTS))
def test_title_and_artists_never_touch(title, artists, bottom):
    layout = lay_out_song(title, artists, TOP, bottom)
    assert layout.artists.ink_top() - layout.title.ink_bottom() >= MIN_GAP
    assert layout.artists.ink_bottom() <= bottom + 8  # still above the playlist's name
    for block in layout:
        assert all(block.font().getlength(line) <= COLUMN_WIDTH for line in block.lines)


def test_text_is_as_large_as_it_fits():
    def sizes(title, artists):
        layout = lay_out_song(title, artists, TOP, 190)
        return layout.title.size, layout.artists.size
    assert sizes("No Reason", "Tōth") == (LARGE, LARGE)
    assert sizes("Go", "Adam Ratner, Jacob Mann, Sam Wilkes") == (LARGE, MEDIUM)
    assert sizes("Into the Wave", "Adam Ratner, Jacob Mann, Sam Wilkes, Tamir Barzilay") == (MEDIUM, MEDIUM)


def test_only_songs_too_long_for_small_text_are_cut():
    layout = lay_out_song(TITLES[-2], "Someone With A Name, " * 30, TOP, 190)
    assert layout.title.lines[-1].endswith("...") and layout.artists.lines[-1].endswith("...")
    short = lay_out_song(TITLES[-2], "Lady Gaga", TOP, 190)
    assert short.artists.lines == ["Lady Gaga"]
