"""Local files: Spotify plays them, but has no cover or album page for them."""
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from PIL import Image, ImageChops

from lib.clock import Clock
from lib.spotify_user import SpotifyUser


def local_track(album="Demo Tape", artist="My Band"):
    return {"name": "Garage Take 3", "is_local": True, "uri": "spotify:local:x",
            "artists": [{"name": artist, "uri": None}],
            "album": {"name": album, "uri": None, "images": []}}


@pytest.fixture
def user(save_token):
    save_token()
    user = SpotifyUser("Me", single_user=True)
    user.sp, user.dt = MagicMock(), datetime
    user.sp.album.side_effect = TypeError("spotipy can't look up None")
    return user


@pytest.mark.parametrize("album", ["Demo Tape", ""])
def test_playing_local_file(user, album):
    info = user.get_currently_playing_info({"timestamp": 1, "context": None, "item": local_track(album)})
    assert info == ("Garage Take 3", "My Band", " is listening to", "album", album, None, album)


def test_recently_played_local_file(user):
    recent = {"items": [{"track": local_track(), "played_at": "2026-12-30T00:00:00.000Z", "context": None}]}
    info = user.get_track_info_from_recent(recent, 1)
    assert info[0] == "Garage Take 3" and info[-2:] == (None, "Demo Tape")


def test_local_file_replaces_the_previous_cover_with_na():
    clock = Clock()
    for size in ("resize", "thumbnail"):
        side = 46 if size == "thumbnail" else 200
        Image.new("RGB", (side, side), "black").save(f"cache/album_art/AlbumImage_{size}.PNG")
    clock.image_obj.draw_album_image(False)  # a normal track was showing, NA has never been drawn

    clock.track_image_link, clock.album_name_1 = None, "Demo Tape"
    clock.flip_to_dark = False
    clock.image_obj.clear_image()
    clock.handle_album_art((0, 0))

    na = Image.open("cache/album_art/NA_dither.PNG").convert("L")
    shown = clock.image_obj.get_image_obj().convert("L").crop((0, 0, *na.size))
    assert ImageChops.difference(shown, na).getbbox() is None
