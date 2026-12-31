"""Local files: Spotify plays them, but has no cover or album page for them."""
import io
from unittest.mock import MagicMock

import pytest
import requests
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
    user.login.sp = MagicMock()
    user.login.sp.album.side_effect = TypeError("spotipy can't look up None")
    return user


@pytest.mark.parametrize("album", ["Demo Tape", ""])
def test_playing_local_file(user, album):
    info = user.get_currently_playing_info({"timestamp": 1, "context": None, "item": local_track(album)})
    assert info == ("Garage Take 3", "My Band", " is listening to", "album", album, None, album)


def test_recently_played_local_file(user):
    recent = {"items": [{"track": local_track(), "played_at": "2026-12-30T00:00:00.000Z", "context": None}]}
    info = user.get_track_info_from_recent(recent, 1)
    assert info[0] == "Garage Take 3" and info[-2:] == (None, "Demo Tape")


def test_local_file_replaces_the_previous_cover_with_na(monkeypatch):
    clock = Clock()
    black = io.BytesIO()
    Image.new("RGB", (300, 300), "black").save(black, "PNG")
    monkeypatch.setattr(requests, "get", lambda link, timeout: MagicMock(content=black.getvalue()))
    assert clock.album_art.show("https://i/1").full.getextrema() == (0, 0)  # a normal track was showing

    shown = clock.album_art.show(None).full
    assert shown.getextrema() != (0, 0)
    assert ImageChops.difference(shown, clock.album_art.not_available().full).getbbox() is None
