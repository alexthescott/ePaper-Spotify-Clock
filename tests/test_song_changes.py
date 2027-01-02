"""Noticing a new song between full refreshes, without asking Spotify too often."""
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from spotipy.exceptions import SpotifyException

from lib.clock import Clock
from lib.spotify_user import SpotifyUser


def playing(uri, progress=0, duration=200, is_playing=True):
    return {"timestamp": 1, "is_playing": is_playing, "progress_ms": progress * 1000,
            "item": {"uri": uri, "name": uri, "duration_ms": duration * 1000}}


@pytest.fixture
def user(save_token, monkeypatch):
    save_token()
    monkeypatch.setattr(SpotifyUser, "limited_until", 0.0)
    user = SpotifyUser("Me", single_user=True)
    user.login.sp = MagicMock()
    user._note_playing(playing("song:1", progress=10))
    user.shows_listening = True
    return user


def test_notices_only_a_different_song(user):
    user.login.sp.currently_playing.return_value = playing("song:1", progress=40)
    assert user.check_song() == (False, 30)
    user.login.sp.currently_playing.return_value = playing("song:2")
    assert user.check_song()[0] is True


def test_checks_right_after_the_song_should_end(user):
    user.login.sp.currently_playing.return_value = playing("song:1", progress=190, duration=200)
    assert user.check_song()[1] == pytest.approx(12, abs=0.1)


@pytest.mark.parametrize("nothing", [None, {"item": None}, playing("song:1", is_playing=False)])
def test_checks_less_often_when_nothing_is_playing(user, nothing):
    user.login.sp.currently_playing.return_value = nothing
    assert user.check_song() == (False, 60)


def test_resuming_the_same_song_matters_only_if_the_screen_says_it_ended(user):
    user.login.sp.currently_playing.return_value = playing("song:1", is_playing=False)
    user.check_song()
    user.login.sp.currently_playing.return_value = playing("song:1", progress=50)
    assert user.check_song()[0] is False  # a short pause, still "is listening to"
    user.shows_listening = False  # "1 hour ago"
    assert user.check_song()[0] is True


def test_no_checks_while_logged_out(user):
    user.login.needs_reauth = True
    assert user.next_song_check() is None and user.check_song() == (False, None)
    assert not user.login.sp.currently_playing.called


def test_rate_limit_stops_every_kind_of_request(user):
    user.login.sp.currently_playing.side_effect = SpotifyException(429, -1, "slow down", headers={"Retry-After": "7200"})
    user.check_song()
    changed, wait = user.check_song()
    assert not changed and wait == pytest.approx(7200, abs=5)
    user.get_spotipy_info()
    user._recently_played()
    assert user.login.sp.currently_playing.call_count == 1
    assert not user.login.sp.current_user_recently_played.called
    other = SpotifyUser("You", single_user=False, main_user=False)
    assert other.is_rate_limited()  # the limit is shared


def test_real_client_keeps_spotifys_retry_after(user, monkeypatch):
    """spotipy's own session loses it, so this runs against a real local server."""
    monkeypatch.undo()
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(429)
            self.send_header("Retry-After", "1234")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = user.login._new_client()
        client.auth_manager = MagicMock()
        client.auth_manager.get_access_token.return_value = "token"
        client.prefix = f"http://127.0.0.1:{server.server_port}/"
        user.login.sp = client
        changed, _ = user.check_song()
        assert not changed and len(hits) == 1
        assert SpotifyUser.limited_until - datetime.now().timestamp() == pytest.approx(1234, abs=5)
    finally:
        server.shutdown()
        SpotifyUser.limited_until = 0.0


def test_playlist_name_is_only_looked_up_once(user):
    user.login.sp.playlist.return_value = {"name": "Mix"}
    track = {"context": {"type": "playlist", "uri": "spotify:playlist:1"}}
    assert [user.get_context_from_json(track) for _ in range(3)] == [("playlist", "Mix")] * 3
    assert user.login.sp.playlist.call_count == 1


@pytest.mark.parametrize("status, name", [(404, "DJ"), (429, ""), (502, "")])
def test_only_an_unlisted_playlist_is_called_dj(user, status, name):
    user.login.sp.playlist.side_effect = SpotifyException(status, -1, "no")
    assert user.get_context_from_json({"context": {"type": "playlist", "uri": "spotify:playlist:dj"}}) == ("playlist", name)


class Stop(BaseException):
    pass


@pytest.fixture
def simulate(monkeypatch):
    """Runs the real loop on a pretend clock. songs is [(minute it starts, uri or None)]."""
    def run(songs, minutes, start=datetime(2026, 12, 30, 16, 20, 10)):
        now = [start]
        clock = Clock()
        clock.display.epd = MagicMock()
        result = SimpleNamespace(full=[], ticks=[], requests=0, weather=0)
        user = clock.users[0]
        user.login.sp, user.login.needs_reauth, user.login.token_expires_at = MagicMock(), False, None
        elapsed = lambda: (now[0] - start).total_seconds()

        def fetch(**kwargs):
            result.requests += 1
            begun, uri = [s for s in songs if s[0] * 60 <= elapsed()][-1]
            ends = next((s[0] for s in songs if s[0] > begun), 10 ** 6)
            return playing(uri, elapsed() - begun * 60, (ends - begun) * 60) if uri else None

        def pause(seconds):
            assert seconds >= 0
            now[0] += timedelta(seconds=seconds + 0.01)
            if elapsed() > minutes * 60:
                raise Stop
            return False

        def draw_to_epd():
            now[0] += timedelta(seconds=8)
            result.full.append((round(elapsed()), user.playing_uri))

        def weather():
            result.weather += 1
            clock.weather_info = (70, 75, 60)
        monkeypatch.setattr("lib.clock.dt", SimpleNamespace(now=lambda: now[0]))
        monkeypatch.setattr("lib.clock.time", lambda: now[0].timestamp())
        monkeypatch.setattr("lib.clock.monotonic", lambda: now[0].timestamp())
        monkeypatch.setattr("lib.spotify_user.time.time", lambda: now[0].timestamp())
        monkeypatch.setattr(user.login, "keep_fresh", lambda: None)
        user.login.sp.currently_playing.side_effect = fetch
        monkeypatch.setattr(clock, "pause", pause)

        def build_image(time_str):
            user._note_playing(fetch())
            user.shows_listening = user.song_ends_at is not None
        monkeypatch.setattr(clock, "build_image", build_image)
        monkeypatch.setattr(clock.display, "send", lambda image: draw_to_epd())
        monkeypatch.setattr(clock, "push_time", result.ticks.append)
        monkeypatch.setattr(clock, "set_weather", weather)
        monkeypatch.setattr(clock, "set_sunset_info", lambda: None)
        with pytest.raises(Stop):
            clock.tick_tock()
        return result
    return run


def test_new_songs_appear_within_seconds(simulate):
    result = simulate([(0, "a"), (4.4, "b"), (8.1, "c"), (12.7, "d")], minutes=16)
    for begins, uri in ((4.4, "b"), (8.1, "c"), (12.7, "d")):
        shown = min(at for at, on_screen in result.full if on_screen == uri)
        assert 0 < shown - begins * 60 <= 60  # normally about 10s, more if the screen had just refreshed


def test_skipping_through_songs_refreshes_once_a_minute(simulate):
    result = simulate([(i / 6, f"song {i}") for i in range(120)], minutes=15)  # a new song every 10 seconds
    gaps = [b[0] - a[0] for a, b in zip(result.full, result.full[1:])]
    assert min(gaps) >= 60


def test_first_song_after_a_silence_appears_quickly(simulate):
    for begins in (5.1, 6.0, 7.3, 8.8):
        result = simulate([(0, None), (begins, "a")], minutes=13)
        shown = min(at for at, on_screen in result.full if on_screen == "a")
        assert 0 < shown - begins * 60 <= 75


def test_silence_causes_no_extra_refreshes(simulate):
    result = simulate([(0, None)], minutes=30)
    assert len(result.full) <= 11 and result.requests <= 42
    assert len(result.ticks) >= 18  # the minutes still change


def test_requests_stay_modest_while_playing(simulate):
    result = simulate([(i * 3.5, f"song {i}") for i in range(40)], minutes=60)
    assert result.requests <= 60 * 3.2


def test_weather_keeps_its_own_schedule(simulate):
    result = simulate([(i * 1.5, f"song {i}") for i in range(60)], minutes=61)
    assert 4 <= result.weather <= 5
