"""Podcast episodes: Spotify only sends them if asked, and never in the history."""
import json
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from lib.clock import Clock
from lib.spotify_user import SpotifyUser


def episode(name="The Bridge", show="Night Radio", art="https://i/ep1", is_playing=True, timestamp=1, context="show"):
    return {"timestamp": timestamp, "is_playing": is_playing, "progress_ms": 1000, "currently_playing_type": "episode",
            "context": {"type": context, "uri": f"spotify:{context}:1"} if context else None,
            "item": {"type": "episode", "uri": f"spotify:episode:{name}", "name": name, "duration_ms": 3_600_000,
                     "images": [{"url": art}] if art else [],
                     "show": {"name": show, "images": [{"url": "https://i/show"}]}}}


def song(played_ago=0):
    return {"items": [{"played_at": "2026-12-30T00:00:00.000Z", "context": None, "track": {
        "name": "Song", "artists": [{"name": "Band"}], "album": {"name": "LP", "uri": "spotify:album:1", "images": [{"url": "https://i/lp"}]}}}],
        "cursors": {"after": str(int((time.time() - played_ago) * 1000))}}


def connect(user):
    user.login.sp, user.login.needs_reauth = MagicMock(), False
    user.login.sp.album.return_value = {"name": "LP"}
    user.login.sp.playlist.return_value = {"name": "Mix"}
    return user


@pytest.fixture
def user(save_token):
    save_token()
    return connect(SpotifyUser("Me", single_user=True))


@pytest.mark.parametrize("context", ["show", None])
def test_playing_episode(user, context):
    user.login.sp.currently_playing.return_value = episode(context=context)
    assert user.get_spotipy_info() == ("The Bridge", "Night Radio", " is listening to", "show", "Night Radio", "https://i/ep1", "Night Radio")
    assert user.is_podcast
    assert "episode" in user.login.sp.currently_playing.call_args.kwargs["additional_types"]


def test_episode_in_a_playlist_names_the_playlist(user):
    user.login.sp.currently_playing.return_value = episode(context="playlist")
    assert user.get_spotipy_info()[3:5] == ("playlist", "Mix")


def test_episode_without_its_own_art_uses_the_shows(user):
    user.login.sp.currently_playing.return_value = episode(art=None)
    assert user.get_spotipy_info()[5] == "https://i/show"


def test_looks_again_when_spotify_leaves_the_episode_out(user):
    user.login.sp.currently_playing.return_value = {**episode(), "item": None}
    user.login.sp.current_playback.return_value = episode()
    assert user.get_spotipy_info()[0] == "The Bridge"


def test_finished_episode_is_remembered_until_music_plays(user):
    user.login.sp.currently_playing.return_value = episode(timestamp=1)  # Spotify's timestamp is when it started
    user.get_spotipy_info()
    user.login.sp.currently_playing.return_value = None
    user.login.sp.current_user_recently_played.return_value = song(played_ago=3600)
    info = user.get_spotipy_info()
    assert info[:3] == ("The Bridge", "Night Radio", "is listening to") and user.is_podcast

    user.login.sp.current_user_recently_played.return_value = song(played_ago=-1)
    assert user.get_spotipy_info()[0] == "Song" and not user.is_podcast


def test_paused_episode_ages(user):
    user.login.sp.currently_playing.return_value = episode(is_playing=False, timestamp=int((time.time() - 7200) * 1000))
    user.get_spotipy_info()
    user.login.sp.currently_playing.return_value = None
    user.login.sp.current_user_recently_played.return_value = song(played_ago=86400)
    assert user.get_spotipy_info()[2] == "2 hours ago"


def test_reads_what_older_versions_saved(user):
    Path("cache/context.json").write_text(json.dumps({"context": [{"position": side, "track_name": "T", "artist_name": "A", "context_type": "album",
        "context_name": "LP", "track_image_link": None, "album_name": "LP", "unix_timestamp": 1} for side in ("left", "right")]}))
    user.login.sp.currently_playing.side_effect = OSError("offline")
    assert user.get_spotipy_info()[0] == "T" and not user.is_podcast


def test_next_episode_of_the_same_show_gets_its_own_cover(save_token, monkeypatch):
    save_token()
    clock = Clock()
    user = connect(clock.users[0])
    clock.weather_info, clock.sunset_info = (70, 75, 60), (17, 0)
    fetched = []
    monkeypatch.setattr(requests, "get", lambda link, timeout: fetched.append(link) or MagicMock(content=Path("Icons/album_na/NA.png").read_bytes()))
    for art in ("https://i/ep1", "https://i/ep1", "https://i/ep2"):
        user.login.sp.currently_playing.return_value = episode(art=art)
        clock.build_image("4:20pm")
    assert fetched == ["https://i/ep1", "https://i/ep2"]
